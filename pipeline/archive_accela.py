"""Phase 0b: archive Accela Citizen Access (City of Atlanta, Building module) before the OPAL cutover.

Tier 2: weekly date-range searches, newest first, saved as the portal's own CSV export
        ("Download results"). Every record found is queued for detail pages.
Tier 3: detail pages for high-signal types (demolition, new, addition, alteration, conversion).
Tier 4: detail pages for all other non-trade types.
Tier 5: supplemental tabs for tier-3 records (inspection list pages beyond the first).
Tier 6: detail pages for trade permits (electrical, plumbing, HVAC, ...).
Tier 7: supplemental tabs for tier-4 and tier-6 records.

Detail pages are saved fully expanded: collapsible sections are opened (client-side, no
requests) and the sections the page loads by AJAX (Related Records, Processing Status,
Fees) are awaited. Their raw AJAX responses are also saved to related/, workflow/ and fees/.
A record whose page did not fully expand is marked `incomplete`.

Raw only, no parsing. Resumable from data/raw/accela/checkpoint.sqlite.
Scraper rules: one request every 2-3 s with jitter, single concurrency, one browser context,
identified User-Agent, exponential backoff, and a hard stop on any CAPTCHA, block page or
login wall (never bypassed).
"""
import argparse
import csv
import gzip
import io
import logging
import random
import re
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from pipeline.config import ROOT, load_config, user_agent_suffix
from pipeline.rawstore import write_once

log = logging.getLogger("accela")
DATE_FMT = "%m/%d/%Y"
FORM = "#ctl00_PlaceHolderMain_generalSearchForm_"
SEARCH_BTN = "#ctl00_PlaceHolderMain_btnNewSearch"
EXPORT_BTN = "[id$='gdvPermitListtop4btnExport']"
GRID = "table[id*='gdvPermitList']"
NO_RESULTS = "returned no results"
DETAIL_TIERS = (3, 4, 6)
SUPP_TIERS = {5: (3,), 7: (4, 6)}  # supplemental tier -> detail tiers it covers
# Collapsible sections: (toggle link, content row, label). Expanding is client-side only.
TOGGLES = (("lnkMoreDetail", "TRMoreDetail", "More Details"),
           ("lnkAddtional", "trADIList", "Additional Information"),
           ("lnkASI", "trASIList", "Application Information"),
           ("lnkParcelList", "trParcelList", "Parcel Information"))
# Sections loaded by AJAX page methods on every detail page: section header id -> (folder, methods).
AJAX_SECTIONS = {"ctl00_PlaceHolderMain_shRelatedPermit": ("related", ("GetBuildCapTree",)),
                 "ctl00_PlaceHolderMain_shProcessStatus": ("workflow", ("GetProcessingData",)),
                 "ctl00_PlaceHolderMain_shFee": ("fees", ("DisplayFeePaid", "DisplayFeeNoPaid"))}
AJAX_METHODS = {m: folder for folder, ms in AJAX_SECTIONS.values() for m in ms}


class Halt(Exception):
    """CAPTCHA, block page or login wall. Stop and alert; never bypass."""


class Retryable(Exception):
    pass


class StopRun(Exception):
    pass


# ---------------------------------------------------------------- pure helpers (tested)

def week_grid(earliest: date, end: date, days: int = 7) -> list[tuple[date, date]]:
    """Fixed Sunday-anchored windows covering earliest..end, newest first."""
    start = earliest - timedelta(days=(earliest.weekday() + 1) % 7)  # back to Sunday
    out = []
    while start <= end:
        out.append((start, start + timedelta(days=days - 1)))
        start += timedelta(days=days)
    return out[::-1]


def classify(record_id: str, record_type: str, description: str, rules: dict) -> int:
    """Detail-page tier for a record: 3 high-signal, 4 other non-trade, 6 trade."""
    if re.search(rules["legacy_type"], record_type or ""):
        if re.search(rules["legacy_trade_prefix"], record_id):
            return 6
        if re.search(rules["legacy_building_prefix"], record_id) and re.search(rules["legacy_high_signal_desc"], description or ""):
            return 3
        return 4
    if re.search(rules["trade_type"], record_type or ""):
        return 6
    if re.search(rules["high_signal_type"], record_type or ""):
        return 3
    return 4


def parse_export(raw: bytes, start: date, end: date) -> list[dict]:
    """Parse and validate a results CSV; every row must fall inside the window."""
    text = raw.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    if (reader.fieldnames or [])[:2] != ["Date", "Record Number"]:  # header may or may not be quoted
        raise Retryable(f"unexpected export header: {text[:80]!r}")
    rows = list(reader)
    for r in rows:
        d = datetime.strptime(r["Date"], DATE_FMT).date()
        if not start <= d <= end:
            raise Retryable(f"export contains {r['Record Number']} dated {d}, outside {start}..{end} (stale session?)")
    return rows


def shows_record(html: str, record_id: str) -> bool:
    """True if the page's record header (lblPermitNumber) names this record."""
    return re.search(rf'id="ctl00_PlaceHolderMain_lblPermitNumber"[^>]*>\s*{re.escape(record_id)}\s*<', html) is not None


def paged_inspection_grids(html: str) -> list[str]:
    """Inspection grids on a detail page that have more than one page (need postbacks)."""
    return sorted(set(re.findall(r"InspectionList\$(gv\w+)\$ctl\d+\$ctl\d+", html)))


def priority_band(opened: str, record_type: str, bands: list[dict]) -> int:
    """Index of the first tier3_priority band a record falls in (len(bands) if none)."""
    for i, b in enumerate(bands):
        if (str(b.get("start", "0000")) <= opened <= str(b.get("end", "9999"))
                and re.search(b.get("type", ""), record_type or "")):
            return i
    return len(bands)


def skip_reason(record_id: str, record_type: str, tier: int, a: dict, crosswalk=None) -> str | None:
    """Why a record is left out of a detail tier (None = fetch it)."""
    if a.get("skip_records") and re.search(a["skip_records"], record_id or ""):
        return "temporary record number"
    if tier == 4 and a.get("tier4_skip_non_permit") and crosswalk is not None \
            and crosswalk.known_type(record_type):
        try:
            if crosswalk.classify(record_id, record_type)["kind"] == "non_permit":
                return "not a construction permit"
        except KeyError:            # unknown legacy prefix: keep it
            return None
    return None


def expanded_in_html(html: str) -> list[str]:
    """Collapsible sections present in saved HTML but still hidden (display: none)."""
    hidden = []
    for link, row, label in TOGGLES:
        if f'id="{link}"' in html:
            m = re.search(rf'<tr[^>]*id="{row}"[^>]*>', html)
            if not m or re.search(r"display:\s*none", m.group(0)):
                hidden.append(label)
    return hidden


def safe_name(record_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", record_id)


# ---------------------------------------------------------------- checkpoint

SCHEMA = """
CREATE TABLE IF NOT EXISTS windows(
  start TEXT, end TEXT, status TEXT DEFAULT 'pending', rows INTEGER, attempts INTEGER DEFAULT 0,
  http_status INTEGER, note TEXT, path TEXT, sha256 TEXT, updated_at TEXT, PRIMARY KEY(start, end));
CREATE TABLE IF NOT EXISTS records(
  record_id TEXT PRIMARY KEY, opened TEXT, record_type TEXT, tier INTEGER, window_start TEXT,
  status TEXT DEFAULT 'pending', attempts INTEGER DEFAULT 0, http_status INTEGER, note TEXT,
  path TEXT, sha256 TEXT, bytes INTEGER, updated_at TEXT);
CREATE INDEX IF NOT EXISTS records_queue ON records(tier, status, opened);
CREATE TABLE IF NOT EXISTS events(ts TEXT, kind TEXT, detail TEXT);
"""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Checkpoint:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript(SCHEMA)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(records)")}
        for col, typ in (("supp_status", "TEXT"), ("supp_note", "TEXT"), ("supp_pages", "INTEGER")):
            if col not in cols:
                self.db.execute(f"ALTER TABLE records ADD COLUMN {col} {typ}")
        # Spec v2 renumbered tiers: trade detail pages moved from tier 5 to tier 6.
        self.db.execute("UPDATE records SET tier=6 WHERE tier=5")
        self.db.commit()

    def event(self, kind, detail=""):
        self.db.execute("INSERT INTO events VALUES(?,?,?)", (now(), kind, str(detail)[:2000]))
        self.db.commit()

    def add_windows(self, windows):
        self.db.executemany("INSERT OR IGNORE INTO windows(start, end, updated_at) VALUES(?,?,?)",
                            [(s.isoformat(), e.isoformat(), now()) for s, e in windows])
        self.db.commit()

    def set_window(self, start, end, **kw):
        kw["updated_at"] = now()
        cols = ", ".join(f"{k}=?" for k in kw)
        self.db.execute(f"UPDATE windows SET {cols} WHERE start=? AND end=?", (*kw.values(), start, end))
        self.db.commit()

    def set_record(self, rid, **kw):
        kw["updated_at"] = now()
        cols = ", ".join(f"{k}=?" for k in kw)
        self.db.execute(f"UPDATE records SET {cols} WHERE record_id=?", (*kw.values(), rid))
        self.db.commit()

    def add_records(self, rows, window_start, rules):
        added = 0
        for r in rows:
            rid = r["Record Number"].strip()
            if not rid:
                continue
            opened = datetime.strptime(r["Date"], DATE_FMT).date().isoformat()
            tier = classify(rid, r["Record Type"], r["Description"], rules)
            cur = self.db.execute(
                "INSERT OR IGNORE INTO records(record_id, opened, record_type, tier, window_start, updated_at) VALUES(?,?,?,?,?,?)",
                (rid, opened, r["Record Type"], tier, window_start, now()))
            added += cur.rowcount
        self.db.commit()
        return added

    def counts(self):
        w = dict(self.db.execute("SELECT status, COUNT(*) FROM windows GROUP BY status").fetchall())
        r = {}
        for tier, status, n in self.db.execute("SELECT tier, status, COUNT(*) FROM records GROUP BY tier, status"):
            r.setdefault(tier, {})[status] = n
        return w, r


# ---------------------------------------------------------------- browser session

class Session:
    """One headed Chromium, one context, single concurrency, paced requests."""

    def __init__(self, cfg, pw):
        self.cfg, self.a, self.pw = cfg, cfg["accela"], pw
        self.base = self.a["base_url"]
        self.search_url = f"{self.base}/Cap/CapHome.aspx?module={self.a['module']}&TabName={self.a['module']}"
        self.last_request = 0.0
        self.last_status = None
        self.ajax = {}
        self.browser = self.ctx = self.page = None
        self.open()

    def open(self):
        self.close()
        self.browser = self.pw.chromium.launch(headless=self.a["headless"])
        probe = self.browser.new_page()  # about:blank, no network: read the browser's real UA
        real_ua = probe.evaluate("navigator.userAgent")
        probe.close()
        self.ua = f"{real_ua} {user_agent_suffix(self.cfg)}"
        self.ctx = self.browser.new_context(user_agent=self.ua, accept_downloads=True)
        self.ctx.set_default_timeout(self.a["page_timeout_s"] * 1000)
        self.page = self.ctx.new_page()
        self.page.on("response", self._on_response)
        log.info("browser open (headless=%s) UA=%s", self.a["headless"], self.ua)

    def close(self):
        for obj in (self.ctx, self.browser):
            try:
                if obj:
                    obj.close()
            except Exception:
                pass

    def _on_response(self, resp):
        if "accela.com" not in resp.url:
            return
        if resp.request.resource_type == "document":
            self.last_status = resp.status
        for m in AJAX_METHODS:
            if f"CapDetail.aspx/{m}" in resp.url:
                self.ajax[m] = resp

    def pace(self):
        wait = random.uniform(self.a["min_delay_s"], self.a["max_delay_s"]) - (time.monotonic() - self.last_request)
        if wait > 0:
            time.sleep(wait)
        self.last_request = time.monotonic()

    def check_halt(self):
        """Stop on Cloudflare challenge/block, CAPTCHA or login wall."""
        pg = self.page
        title = (pg.title() or "").lower()
        url = pg.url.lower()
        if "attention required" in title or "just a moment" in title or "cloudflare" in title:
            raise Halt(f"Cloudflare page '{pg.title()}' at {pg.url}")
        if pg.locator("iframe[src*='challenges.cloudflare.com'], iframe[src*='recaptcha'], iframe[src*='hcaptcha'], .g-recaptcha, .cf-turnstile").count():
            raise Halt(f"CAPTCHA widget at {pg.url}")
        if "/login.aspx" in url:
            raise Halt(f"redirected to login at {pg.url}")
        body = pg.locator("body").inner_text(timeout=10000).lower() if pg.locator("body").count() else ""
        if "you have been blocked" in body or "verify you are human" in body:
            raise Halt(f"block text on {pg.url}")
        if self.last_status in (401, 403, 429):
            raise Halt(f"HTTP {self.last_status} at {pg.url}")

    def error_text(self) -> str | None:
        if "error.aspx" in self.page.url.lower():
            body = self.page.locator("body").inner_text()
            m = re.search(r"An error has occurred\.?\s*([^\n]*)", body)
            return m.group(1).strip() if m else "Error.aspx"
        return None

    def open_search(self):
        self.pace()
        self.page.goto(self.search_url, wait_until="load")
        self.check_halt()
        if self.error_text():
            raise Retryable(f"search page error: {self.error_text()}")
        self.page.wait_for_selector(FORM + "txtGSStartDate")

    def set_dates(self, start: date, end: date):
        for field, d in (("txtGSStartDate", start), ("txtGSEndDate", end)):
            v = d.strftime(DATE_FMT)
            el = self.page.locator(FORM + field)
            el.fill(v)
            el.evaluate("(e, v) => { e.value = v; }", v)  # the date widget can reset typed values
        for field, d in (("txtGSStartDate", start), ("txtGSEndDate", end)):
            got = self.page.locator(FORM + field).input_value()
            if got != d.strftime(DATE_FMT):
                raise Retryable(f"{field} holds {got!r}, expected {d.strftime(DATE_FMT)}")

    def submit_search(self):
        self.pace()
        pg = self.page
        pg.click(SEARCH_BTN)
        # Poll rather than wait_for_function: a single match navigates to CapDetail mid-check.
        give_up = time.monotonic() + self.a["page_timeout_s"]
        while True:
            try:
                url, title = pg.url.lower(), (pg.title() or "").lower()
                if ("capdetail" in url or "error.aspx" in url or "/login.aspx" in url
                        or any(k in title for k in ("attention required", "just a moment", "cloudflare"))
                        or pg.locator(GRID).count() or NO_RESULTS in pg.locator("body").inner_text(timeout=5000)):
                    break
            except Exception:
                pass  # page is navigating
            if time.monotonic() > give_up:
                self.check_halt()
                raise Retryable("search did not return within timeout")
            pg.wait_for_timeout(500)
        pg.wait_for_load_state("load")
        pg.wait_for_timeout(1000)
        self.check_halt()
        err = self.error_text()
        if err:
            raise Retryable(f"search error: {err}")

    # -------------------------------------------------- tier 2

    def search_window(self, start: date, end: date) -> tuple[list[dict], bytes | None]:
        self.ctx.clear_cookies()  # new ASP.NET session: exports otherwise include earlier searches
        self.open_search()
        self.set_dates(start, end)
        self.submit_search()
        if NO_RESULTS in self.page.locator("body").inner_text():
            return [], None
        if not self.page.locator(EXPORT_BTN).count():
            raise Retryable("results grid has no Download results link")
        self.pace()
        with self.page.expect_download(timeout=self.a["export_timeout_s"] * 1000) as dl:
            self.page.click(EXPORT_BTN)
        raw = Path(dl.value.path()).read_bytes()
        self.check_halt()
        rows = parse_export(raw, start, end)
        if not rows:
            raise Retryable("grid showed results but export was empty")
        shown = re.search(r"Showing \d+-\d+ of (\d+)\b(?!\+)", self.page.locator("body").inner_text())
        if shown and int(shown.group(1)) != len(rows):
            raise Retryable(f"grid says {shown.group(1)} results, export has {len(rows)}")
        return rows, raw

    # -------------------------------------------------- tiers 3-7

    def open_record(self, rid: str) -> bool:
        """Navigate to a record's detail page via the public search form. False if not found."""
        self.open_search()
        self.set_dates(date(1999, 1, 1), date.today())
        self.page.fill(FORM + "txtGSPermitNumber", rid)
        self.ajax = {}
        self.submit_search()
        if "capdetail" not in self.page.url.lower():
            if NO_RESULTS in self.page.locator("body").inner_text():
                return False
            link = self.page.locator(f"{GRID} a[href*='CapDetail']", has_text=re.compile(rf"^\s*{re.escape(rid)}\s*$")).first
            if not link.count():
                return False
            self.pace()
            self.ajax = {}
            link.click()
            self.page.wait_for_url(re.compile("CapDetail", re.I))
            self.page.wait_for_load_state("load")
        self.check_halt()
        err = self.error_text()
        if err:
            raise Retryable(f"detail error: {err}")
        if not shows_record(self.page.content(), rid):
            raise Retryable(f"detail page does not show record {rid}")
        return True

    def fetch_detail(self, rid: str):
        """Fully expanded detail page. Returns (html, {method: raw AJAX body}, [problems]) or None."""
        if not self.open_record(rid):
            return None
        pg = self.page
        html0 = pg.content()
        expected = [m for sec, (_, ms) in AJAX_SECTIONS.items() if f'id="{sec}"' in html0 for m in ms]
        give_up = time.monotonic() + self.a["ajax_timeout_s"]
        while any(m not in self.ajax for m in expected) and time.monotonic() < give_up:
            pg.wait_for_timeout(500)
        pg.wait_for_timeout(1000)  # let the AJAX sections render into the page
        problems, bodies = [], {}
        for m in expected:
            r = self.ajax.get(m)
            if r is None or not r.ok:
                problems.append(f"{m} not loaded" + (f" (HTTP {r.status})" if r is not None else ""))
                continue
            try:
                bodies[m] = r.text()
            except Exception as e:
                problems.append(f"{m} body unreadable: {type(e).__name__}")
        # Open every collapsible section first (client-side, no requests), then verify them all:
        # More Details contains the other sections, so it only shows labels once they are open too.
        present = [(link, row, label) for link, row, label in TOGGLES if pg.locator(f"#{link}").count()]
        for link, row, label in present:
            target = pg.locator(f"#{row}")
            try:
                if target.count() and not target.is_visible():
                    pg.locator(f"#{link}").click(timeout=10000)
                for _ in range(20):  # the toggle opens a moment after the click
                    if target.is_visible():
                        break
                    pg.wait_for_timeout(250)
            except Exception as e:
                problems.append(f"{label} did not expand ({type(e).__name__})")
        for link, row, label in present:
            target = pg.locator(f"#{row}")
            if not (target.count() and target.is_visible() and ":" in target.inner_text(timeout=5000)):
                problems.append(f"{label} did not expand")
        self.check_halt()
        html = pg.content()
        if not shows_record(html, rid):
            raise Retryable(f"detail page does not show record {rid}")
        return html, bodies, problems

    def fetch_inspection_pages(self, rid: str, grids: list[str]):
        """Inspection list pages 2..n (one UpdatePanel postback each). Returns [(grid, page, raw)] or None."""
        if not self.open_record(rid):
            return None
        pg, out = self.page, []
        for grid in grids:
            table = f"#ctl00_PlaceHolderMain_InspectionList_{grid}"
            page_no = 1
            while page_no < self.a["max_inspection_pages"]:
                nxt = pg.locator(f"{table} a[href*='doPostBack']", has_text=re.compile(r"Next"))
                if not nxt.count():
                    break
                before = pg.locator(table).inner_text()
                self.pace()
                with pg.expect_response(lambda r: r.request.method == "POST" and "/Cap/CapDetail.aspx?" in r.url,
                                        timeout=self.a["page_timeout_s"] * 1000) as info:
                    nxt.first.dispatch_event("click")  # the link's own __doPostBack, as a click would run it
                resp = info.value
                body = resp.text()
                if resp.status != 200 or "pageRedirect" in body or "Error.aspx" in body:
                    raise Retryable(f"inspection page postback failed (HTTP {resp.status})")
                for _ in range(30):
                    if pg.locator(table).inner_text() != before:
                        break
                    pg.wait_for_timeout(500)
                else:
                    raise Retryable(f"{grid} did not change after paging")
                self.check_halt()
                page_no += 1
                out.append((grid, page_no, body))
        return out


# ---------------------------------------------------------------- runner

class Archiver:
    def __init__(self, args):
        self.args = args
        self.cfg = load_config()
        self.a = self.cfg["accela"]
        self.raw = ROOT / self.cfg["paths"]["raw_accela"]
        self.manifest = self.raw / "MANIFEST.sha256"
        self.cp = Checkpoint(self.raw / "checkpoint.sqlite")
        self.deadline = datetime.combine(self.cfg["ACCELA_DEADLINE"], datetime.max.time())
        self.consec_failures = 0
        self.pauses = 0
        self.done_this_run = 0
        self.windows_this_run = 0
        self.last_error = ""
        self.started = time.monotonic()
        self.next_progress = self.a["progress_every"]
        self.next_hourly = time.monotonic() + 3600
        self.session = None

    # ---- plan

    def window_range(self):
        end = self.args.end or date.today()
        start = self.args.start or self.a["earliest_date"]
        return [w for w in week_grid(start, end, self.a["window_days"]) if w[1] >= start]

    def pending_windows(self):
        statuses = ("pending", "failed") if self.args.resume else ("pending",)
        q = f"SELECT start, end FROM windows WHERE status IN ({','.join('?' * len(statuses))})"
        params = list(statuses)
        if self.args.start:
            q += " AND end >= ?"; params.append(self.args.start.isoformat())
        if self.args.end:
            q += " AND start <= ?"; params.append(self.args.end.isoformat())
        rows = self.cp.db.execute(q + " ORDER BY end DESC, start DESC", params).fetchall()
        return [(date.fromisoformat(s), date.fromisoformat(e)) for s, e in rows]

    def pending_records(self, tier):
        """Queue for a tier, newest first. Detail tiers 3/4/6; supplemental tiers 5/7."""
        if tier in SUPP_TIERS:
            statuses = ("pending", "failed") if self.args.resume else ("pending",)
            covers = SUPP_TIERS[tier]
            q = (f"SELECT record_id FROM records WHERE tier IN ({','.join('?' * len(covers))}) "
                 f"AND supp_status IN ({','.join('?' * len(statuses))})")
            params = [*covers, *statuses]
        else:
            statuses = ("pending", "failed", "incomplete") if self.args.resume else ("pending",)
            q = f"SELECT record_id FROM records WHERE tier=? AND status IN ({','.join('?' * len(statuses))})"
            params = [tier, *statuses]
        if self.args.start:
            q += " AND opened >= ?"; params.append(self.args.start.isoformat())
        if self.args.end:
            q += " AND opened <= ?"; params.append(self.args.end.isoformat())
        q = q.replace("SELECT record_id FROM", "SELECT record_id, opened, record_type FROM")
        rows = self.cp.db.execute(q + " ORDER BY opened DESC, record_id DESC", params).fetchall()
        if tier in DETAIL_TIERS:
            from pipeline import classify as _cw
            cw = _cw.load() if tier == 4 and self.a.get("tier4_skip_non_permit") else None
            kept = [r for r in rows if not skip_reason(r[0], r[2], tier, self.a, cw)]
            if len(kept) != len(rows):
                log.info("tier %d: %d of %d pending records skipped by skip_records / tier4_skip_non_permit",
                         tier, len(rows) - len(kept), len(rows))
            rows = kept
        bands = self.a.get("tier3_priority") or []
        if tier == 3 and bands:
            rows.sort(key=lambda r: priority_band(r[1], r[2], bands))  # stable: newest first within a band
        return [r[0] for r in rows]

    # ---- failure policy

    def attempt(self, label, fn):
        """Run fn with exponential backoff. Returns (ok, result). Raises Halt/StopRun."""
        delay = 10
        for n in range(1, self.a["attempts_per_item"] + 1):
            try:
                result = fn()
                self.consec_failures = 0
                return True, result
            except Halt:
                raise
            except Exception as e:  # Retryable, Playwright timeouts/errors
                self.consec_failures += 1
                log.warning("%s attempt %d failed (%d consecutive): %s: %s", label, n, self.consec_failures,
                            type(e).__name__, str(e).splitlines()[0][:300] if str(e) else "")
                self.last_error = f"{type(e).__name__}: {str(e)[:300]}"
                if "Target" in str(e) and "closed" in str(e):
                    self.session.open()
                if self.consec_failures >= self.a["failures_before_pause"]:
                    self.pause()
                elif n < self.a["attempts_per_item"]:
                    time.sleep(delay)
                    delay *= 2
        return False, None

    def pause(self):
        self.pauses += 1
        if self.pauses > self.a["max_pauses"]:
            raise StopRun(f"{self.a['failures_before_pause']} consecutive failures after {self.a['max_pauses']} pauses; last error: {self.last_error}")
        log.warning("%d consecutive failures: pausing %d min (pause %d/%d)", self.consec_failures,
                    self.a["pause_minutes"], self.pauses, self.a["max_pauses"])
        self.cp.event("pause", self.last_error)
        time.sleep(self.a["pause_minutes"] * 60)
        self.consec_failures = 0
        self.session.open()

    # ---- tiers

    def run_tier2(self):
        self.cp.add_windows(self.window_range())
        todo = self.pending_windows()
        log.info("tier 2: %d windows pending", len(todo))
        while todo:
            start, end = todo.pop(0)
            s, e = start.isoformat(), end.isoformat()
            ok, res = self.attempt(f"window {s}..{e}", lambda: self.session.search_window(start, end))
            self.cp.db.execute("UPDATE windows SET attempts = attempts + 1 WHERE start=? AND end=?", (s, e))
            if not ok:
                if end > start:  # shrink: split the window and retry the halves
                    mid = start + (end - start) // 2
                    halves = [(mid + timedelta(days=1), end), (start, mid)]
                    self.cp.set_window(s, e, status="split", note=self.last_error)
                    self.cp.add_windows(halves)
                    todo[:0] = halves
                    log.warning("window %s..%s failed; split into %s", s, e, [(a.isoformat(), b.isoformat()) for a, b in halves])
                else:
                    self.cp.set_window(s, e, status="failed", note=self.last_error, http_status=self.session.last_status)
                continue
            rows, raw = res
            if not rows:
                self.windows_this_run += 1
                self.cp.set_window(s, e, status="empty", rows=0, http_status=self.session.last_status)
                log.info("window %s..%s: no records", s, e)
                continue
            path = self.raw / "search" / f"{s}_{e}.csv.gz"
            if path.exists():  # an earlier attempt saved it but did not record it: keep the first copy
                path = path.with_name(f"{s}_{e}.{int(time.time())}.csv.gz")
            digest = write_once(path, raw, self.manifest)
            added = self.cp.add_records(rows, s, self.a["tiers"])
            self.cp.set_window(s, e, status="done", rows=len(rows), http_status=self.session.last_status,
                               path=path.relative_to(self.raw).as_posix(), sha256=digest)
            log.info("window %s..%s: %d rows (%d new records queued)", s, e, len(rows), added)
            self.windows_this_run += 1
            if self.progress(len(rows), tier=2):
                return

    def save(self, folder: str, name: str, data: bytes) -> tuple[Path, str]:
        path = self.raw / folder / name
        if path.exists():  # never overwrite: keep both copies
            stem, _, ext = name.partition(".")
            path = path.with_name(f"{stem}.{int(time.time())}.{ext}")
        return path, write_once(path, data, self.manifest)

    def run_details(self, tier):
        todo = self.pending_records(tier)
        log.info("tier %d: %d records pending", tier, len(todo))
        for rid in todo:
            ok, res = self.attempt(f"detail {rid}", lambda: self.session.fetch_detail(rid))
            self.cp.db.execute("UPDATE records SET attempts = attempts + 1 WHERE record_id=?", (rid,))
            if not ok:
                self.cp.set_record(rid, status="failed", note=self.last_error, http_status=self.session.last_status)
                continue
            if res is None:
                self.cp.set_record(rid, status="empty", note="not found by record-number search",
                                   http_status=self.session.last_status, supp_status="none")
                log.info("detail %s: not found", rid)
                continue
            html, bodies, problems = res
            data = html.encode("utf-8")
            name = safe_name(rid)
            path, digest = self.save("detail", f"{name}.html.gz", data)
            for method, body in bodies.items():
                self.save(AJAX_METHODS[method], f"{name}.{method}.json.gz", body.encode("utf-8"))
            if len(data) < self.a["min_detail_bytes"]:
                problems.append("small page: possibly truncated")
            grids = paged_inspection_grids(html)
            self.cp.set_record(rid, status="incomplete" if problems else "done", http_status=self.session.last_status,
                               bytes=len(data), path=path.relative_to(self.raw).as_posix(), sha256=digest,
                               note="; ".join(problems) or None, supp_status="pending" if grids else "none")
            log.info("detail %s: %d KB, %d AJAX sections%s%s", rid, len(data) // 1024, len(bodies),
                     f", inspections paged ({', '.join(grids)})" if grids else "",
                     f" INCOMPLETE: {'; '.join(problems)}" if problems else "")
            if self.progress(1, tier=tier):
                return

    def run_supplemental(self, tier):
        todo = self.pending_records(tier)
        log.info("tier %d: %d records pending", tier, len(todo))
        for rid in todo:
            (path,) = self.cp.db.execute("SELECT path FROM records WHERE record_id=?", (rid,)).fetchone()
            grids = paged_inspection_grids(gzip.decompress((self.raw / path).read_bytes()).decode("utf-8", "replace"))
            ok, res = self.attempt(f"inspections {rid}", lambda: self.session.fetch_inspection_pages(rid, grids))
            if not ok:
                self.cp.set_record(rid, supp_status="failed", supp_note=self.last_error)
                continue
            if res is None:
                self.cp.set_record(rid, supp_status="empty", supp_note="not found by record-number search")
                continue
            for grid, page_no, body in res:
                self.save("inspections", f"{safe_name(rid)}.{grid}.p{page_no}.html.gz", body.encode("utf-8"))
            self.cp.set_record(rid, supp_status="done", supp_pages=len(res), supp_note=None)
            log.info("inspections %s: %d extra pages", rid, len(res))
            if self.progress(1, tier=tier):
                return

    # ---- reporting

    def progress(self, n, tier) -> bool:
        """Count work done; print summaries. Returns True when --max-records is reached."""
        self.done_this_run += n
        if self.done_this_run >= self.next_progress:
            self.next_progress += self.a["progress_every"]
            self.summary(tier)
        if time.monotonic() >= self.next_hourly:
            self.next_hourly += 3600
            self.tier3_projection()
        return bool(self.args.max_records and self.done_this_run >= self.args.max_records)

    def disk_used(self) -> int:
        return sum(p.stat().st_size for p in self.raw.rglob("*") if p.is_file())

    def summary(self, tier=None):
        w, r = self.cp.counts()
        hours = max((time.monotonic() - self.started) / 3600, 1e-6)
        rate = self.done_this_run / hours
        lines = [f"windows: {w}"] + [f"tier {t}: {r[t]}" for t in sorted(r)]
        if tier:
            remaining = (len(self.pending_windows()) if tier == 2 else len(self.pending_records(tier)))
            unit = "windows" if tier == 2 else "records"
            if tier == 2:
                per_hour = self.windows_this_run / hours  # tier-2 ETA is in windows, not rows
                eta_h = remaining / per_hour if per_hour else float("inf")
            else:
                eta_h = remaining / rate if rate else float("inf")
            eta = datetime.now() + timedelta(hours=min(eta_h, 24 * 365))
            flag = "OK" if eta <= self.deadline else "MISSES DEADLINE"
            lines.append(f"tier {tier} this run: {self.done_this_run} records, {rate:,.0f}/h; "
                         f"{remaining} {unit} left; ETA {eta:%Y-%m-%d %H:%M} vs deadline {self.deadline:%Y-%m-%d} ({flag})")
        lines.append(f"disk used: {self.disk_used() / 1e6:,.1f} MB")
        log.info("PROGRESS\n  " + "\n  ".join(lines))

    def tier3_projection(self):
        pending = self.cp.db.execute("SELECT COUNT(*) FROM records WHERE tier=3 AND status='pending'").fetchone()[0]
        done = self.cp.db.execute(
            "SELECT COUNT(*), MIN(updated_at), MAX(updated_at) FROM records WHERE tier IN (3,4,6) AND status IN ('done','incomplete')").fetchone()
        rate = self.a["assumed_detail_rate_per_hour"]
        if done[0] >= 50:
            span = (datetime.fromisoformat(done[2]) - datetime.fromisoformat(done[1])).total_seconds() / 3600
            if span > 0:
                rate = done[0] / span
        windows_left = self.cp.db.execute("SELECT COUNT(*) FROM windows WHERE status='pending'").fetchone()[0]
        hours_left = (self.deadline - datetime.now()).total_seconds() / 3600
        need = pending / rate
        msg = (f"tier 3 projection: {pending} pending at ~{rate:,.0f}/h = {need:,.0f} h; "
               f"{hours_left:,.0f} h to deadline" + (f"; {windows_left} tier-2 windows not searched yet, so more will be queued" if windows_left else ""))
        if need > hours_left:
            reachable = max(0, int(rate * max(hours_left, 0)))
            row = self.cp.db.execute(
                "SELECT opened FROM records WHERE tier=3 AND status='pending' ORDER BY opened DESC LIMIT 1 OFFSET ?",
                (max(reachable - 1, 0),)).fetchone()
            cutoff = row[0] if row else "n/a"
            log.warning(msg + f". WILL MISS the deadline. Suggest narrowing tier 3 to --start {cutoff} (about {reachable:,} records).")
        else:
            log.info(msg)

    # ---- entry

    def run(self):
        if self.args.status:
            self.summary()
            return 0
        tiers = self.args.tier
        if self.args.dry_run:
            if 2 in tiers:
                windows = self.window_range()
                done = {(s, e) for s, e in self.cp.db.execute("SELECT start, end FROM windows WHERE status!='pending'")}
                todo = [w for w in windows if (w[0].isoformat(), w[1].isoformat()) not in done]
                log.info("dry run tier 2: %d windows in range, %d not yet done (newest %s, oldest %s)",
                         len(windows), len(todo), todo[0] if todo else None, todo[-1] if todo else None)
            for t in [t for t in tiers if t > 2]:
                log.info("dry run tier %d: %d records pending", t, len(self.pending_records(t)))
            self.tier3_projection()
            return 0

        from playwright.sync_api import sync_playwright
        self.cp.event("start", vars(self.args))
        self.tier3_projection()
        try:
            with sync_playwright() as pw:
                self.session = Session(self.cfg, pw)
                try:
                    for t in tiers:
                        if t == 2:
                            self.run_tier2()
                        elif t in SUPP_TIERS:
                            self.run_supplemental(t)
                        else:
                            self.run_details(t)
                        if self.args.max_records and self.done_this_run >= self.args.max_records:
                            break
                finally:
                    self.session.close()
        except Halt as e:
            self.cp.event("halt", e)
            log.critical("STOPPED: %s. A CAPTCHA, block page or login wall appeared. Not bypassing; "
                         "check the site in a normal browser and decide before resuming.", e)
            return 3
        except StopRun as e:
            self.cp.event("stop", e)
            log.critical("STOPPED: %s", e)
            return 2
        except KeyboardInterrupt:
            self.cp.event("interrupted")
            log.warning("interrupted; progress is saved, rerun to resume")
            return 130
        finally:
            self.summary()
        self.cp.event("finish", self.done_this_run)
        return 0


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tier", default="2", help="tier(s) to run, 2-7, in the order given, e.g. 2,3,4")
    ap.add_argument("--start", type=date.fromisoformat, help="earliest date (YYYY-MM-DD)")
    ap.add_argument("--end", type=date.fromisoformat, help="latest date (YYYY-MM-DD)")
    ap.add_argument("--max-records", type=int, help="stop after this many records (tier 2: rows saved; tiers 3-7: records)")
    ap.add_argument("--resume", action="store_true", help="also retry failed and incomplete items (pending items always resume)")
    ap.add_argument("--dry-run", action="store_true", help="show the plan without making requests")
    ap.add_argument("--status", action="store_true", help="print checkpoint counts and exit")
    args = ap.parse_args(argv)
    args.tier = [int(t) for t in str(args.tier).split(",")]
    if any(t not in range(2, 8) for t in args.tier):
        ap.error("--tier must be between 2 and 7")
    return args


def main(argv=None):
    args = parse_args(argv)
    cfg = load_config()
    logdir = ROOT / cfg["paths"]["logs"]
    logdir.mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.FileHandler(logdir / "accela_archive.log", encoding="utf-8"),
                                  logging.StreamHandler(sys.stdout)])
    return Archiver(args).run()


if __name__ == "__main__":
    sys.exit(main())
