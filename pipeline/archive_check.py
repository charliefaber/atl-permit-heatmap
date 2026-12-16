"""Phase 0c: check archived detail pages and write docs/ARCHIVE_CHECK.md.

Light field extraction only (presence checks), not the Phase 1 parser. The report is
committed to a public repo, so examples omit names and show block-level addresses.
"""
import gzip
import html
import re
import sqlite3
from collections import Counter
from datetime import datetime

from pipeline.config import ROOT, load_config

FIELDS = {
    "record type": r"Record \S+ : (.+?) Record Status",
    "status": r"Record Status: (.+?) Create a New Collection",
    "address (work location)": r"Work Location (.+?) (?:\*|City of Atlanta, Esri)",
    "project description": r"Project Description: (.+?) (?:Owner:|More Details|$)",
    "cost of construction": r"Cost of Construction \(\$\) : \$?([\d,]+(?:\.\d+)?)",
    "valuation calculator": r"Valuation Calculator Value: ([\d,]+(?:\.\d+)?)",
    "legacy valuation (KIVA)": r"BUILDING PERMIT VALUATION .*?Value: (\d+(?:\.\d+)?)",
    "square footage": r"(?:Application Square Footage: |Square Footage: )(\d[\d,]*)|Number: (\d+) Rate: [\d.]+ Unit of Measurement: SQFT",
    "dwelling units": r"(?:Housing Units|Total Number of Units): (\d+)|DWELLING UNITS GAINED .*?Number: (\d+)",
    "parcel ID": r"Parcel Number: ?(\d[\dA-Z ]{5,20}?) (?:\*|Block)",
    "fees paid total": r"Total paid fees: \$([\d,]+\.\d\d)",
    "issued date (workflow)": r"Marked as Issued on (\d\d/\d\d/\d{4})",
    "processing status history": r"Processing Status .*?Marked as (\S+)",
    "inspections": r"(Completed \(\d+\)|Upcoming \(\d+\))",
    "owner": r"Owner: (\S)",
    "licensed professional": r"Licensed Professional: (\S)",
}
NUMERIC = {"cost of construction", "valuation calculator", "legacy valuation (KIVA)", "fees paid total", "square footage", "dwelling units"}
AJAX_FILES = (("related", "GetBuildCapTree"), ("workflow", "GetProcessingData"), ("fees", "DisplayFeePaid"), ("fees", "DisplayFeeNoPaid"))


def related_count(raw_html: str) -> int | None:
    """Rows in the Related Records tree (None if the tree never rendered)."""
    i = raw_html.find('id="tableCapTreeList"')
    if i < 0:
        return None
    tbl = raw_html[i:raw_html.find("</table>", i)]
    return len(re.findall(r">\s*[A-Z0-9]{2,8}-[0-9A-Z-]{4,}\s*<", tbl))


def page_text(raw_html: str) -> str:
    t = re.sub(r"(?is)<(script|style|noscript)\b.*?</\1>", " ", raw_html)
    t = re.sub(r"<[^>]+>", " ", t)
    t = html.unescape(t)
    i = t.find("Message Bar")  # skip the site banner and navigation
    return " ".join((t[i:] if i >= 0 else t).split())


def extract(text: str) -> dict:
    out = {}
    for name, pat in FIELDS.items():
        m = re.search(pat, text)
        val = next((g for g in m.groups() if g), None) if m else None
        if val is not None and name in NUMERIC and float(val.replace(",", "")) == 0:
            val = "0"  # present but zero
        out[name] = val
    return out


def block_label(address: str | None) -> str:
    if not address:
        return "-"
    m = re.match(r"(\d+)\s+(.*)", address)
    return f"{int(m.group(1)) // 100 * 100} block {m.group(2)}" if m else address


def main():
    cfg = load_config()
    raw = ROOT / cfg["paths"]["raw_accela"]
    db = sqlite3.connect(raw / "checkpoint.sqlite")
    done = db.execute("SELECT record_id, record_type, tier, opened, path, bytes, note, status FROM records "
                      "WHERE tier IN (3,4,6) AND status IN ('done','incomplete') ORDER BY opened DESC").fetchall()
    other = db.execute("SELECT record_id, status, note FROM records WHERE tier IN (3,4,6) "
                       "AND status IN ('failed','empty') ORDER BY record_id").fetchall()
    statuses = dict(db.execute("SELECT status, COUNT(*) FROM records WHERE tier IN (3,4,6) GROUP BY status").fetchall())
    supp = dict(db.execute("SELECT COALESCE(supp_status,'-'), COUNT(*) FROM records WHERE tier IN (3,4,6) "
                           "AND status IN ('done','incomplete') GROUP BY 1").fetchall())
    halts = db.execute("SELECT ts, kind, detail FROM events WHERE kind IN ('halt','stop','pause') ORDER BY ts").fetchall()
    windows = dict(db.execute("SELECT status, COUNT(*) FROM windows GROUP BY status").fetchall())
    win_rows = db.execute("SELECT COALESCE(SUM(rows),0) FROM windows WHERE status='done'").fetchone()[0]

    pages, problems = [], []
    ajax_have = Counter()
    related_empty = 0
    for rid, rtype, tier, opened, path, nbytes, note, status in done:
        raw_html = gzip.decompress((raw / path).read_bytes()).decode("utf-8", "replace")
        text = page_text(raw_html)
        f = extract(text)
        rc = related_count(raw_html)
        f["related records (rows)"] = None if rc is None else str(rc)
        stem = re.sub(r"[^A-Za-z0-9._-]", "_", rid)
        for folder, method in AJAX_FILES:
            files = sorted((raw / folder).glob(f"{stem}.{method}*.json.gz"))
            ajax_have[method] += bool(files)
            if method == "GetBuildCapTree" and files and gzip.decompress(files[-1].read_bytes()).strip() == b'{"d":""}':
                related_empty += 1
        pages.append((rid, rtype, tier, opened, nbytes, f, status))
        low = text.lower()
        issues = []
        if status == "incomplete":
            issues.append(f"incomplete: {note}")
        if rid not in text:
            issues.append("record number not on page")
        if "login" in low[:300] and "Record Status" not in text:
            issues.append("possible login wall")
        if "you have been blocked" in low or "verify you are human" in low:
            issues.append("block/CAPTCHA text")
        if not f["record type"] or not f["status"]:
            issues.append("missing record header")
        if issues:
            problems.append((rid, ", ".join(issues)))

    n = len(pages)
    cats = Counter("legacy (pre-2010)" if "istorical" in (p[1] or "") else "modern" for p in pages)
    L = ["# Archive check (Phase 0c)", "",
         f"Generated {datetime.now():%Y-%m-%d %H:%M} from `data/raw/accela/checkpoint.sqlite`.", "",
         "## Scope", "",
         f"- Search windows: {windows} ({win_rows:,} result rows saved as CSV exports).",
         f"- Detail pages checked: **{n}** ({', '.join(f'{k}: {v}' for k, v in cats.items()) or 'none'}).",
         f"- Detail statuses (tiers 3/4/6): {statuses}. **Fully expanded: {sum(1 for p in pages if p[6] == 'done')}/{n}**; "
         f"`incomplete` pages are listed at the end.",
         f"- AJAX sections saved as separate raw files: " + ", ".join(f"{m} {ajax_have[m]}/{n}" for _, m in AJAX_FILES) + ".",
         f"- Related Records: {sum(p[5]['related records (rows)'] is not None for p in pages)} pages list related records; "
         f"{related_empty} got an empty server response (no related records).",
         f"- Supplemental tiers 5/7 (inspection pages beyond the first): {supp}.",
         f"- Detail pages not saved: {len(other)} (failed or not found).",
         f"- Opened dates covered: {pages[-1][3] if pages else '-'} to {pages[0][3] if pages else '-'}.",
         "- Valuation coverage across years and categories (a 54-page sample, 2001-2025) is in `docs/RECON.md`.", "",
         "## Field presence", "",
         "Share of saved detail pages where each field appears (a zero value counts as present).", "",
         "| Field | Present | Share | Non-zero (numeric fields) |", "|---|---:|---:|---:|"]
    for name in [*FIELDS, "related records (rows)"]:
        vals = [p[5][name] for p in pages]
        present = sum(v is not None for v in vals)
        nonzero = sum(v not in (None, "0") for v in vals) if name in NUMERIC else None
        L.append(f"| {name} | {present}/{n} | {present / n:.0%} | {'' if nonzero is None else f'{nonzero}/{n}'} |" if n else f"| {name} | 0/0 | - | |")

    L += ["", "### By record type", "", "| Record type | Pages | Valuation (any) | Sq ft | Units | Parcel | Issued date |", "|---|---:|---:|---:|---:|---:|---:|"]
    by_type = {}
    for p in pages:
        by_type.setdefault(p[1], []).append(p[5])
    for rtype, fs in sorted(by_type.items(), key=lambda kv: -len(kv[1])):
        def share(pred):
            return f"{sum(map(pred, fs))}/{len(fs)}"
        L.append(f"| {rtype} | {len(fs)} | "
                 f"{share(lambda f: any(f[k] not in (None, '0') for k in ('cost of construction', 'valuation calculator', 'legacy valuation (KIVA)')))} | "
                 f"{share(lambda f: f['square footage'] not in (None, '0'))} | {share(lambda f: f['dwelling units'] is not None)} | "
                 f"{share(lambda f: f['parcel ID'] is not None)} | {share(lambda f: f['issued date (workflow)'] is not None)} |")

    L += ["", "## Example records", "",
          "Personal names are left out and addresses are shown at block level, because this file is public.", ""]
    picks, seen = [], set()
    for want in (r"\bNew\b", r"Demolition", r"Alteration|Addition|Conversion|Historical"):
        for p in pages:
            if p[0] not in seen and re.search(want, p[1] or ""):
                picks.append(p); seen.add(p[0]); break
    for p in pages:
        if len(picks) >= 3:
            break
        if p[0] not in seen:
            picks.append(p); seen.add(p[0])
    for rid, rtype, tier, opened, nbytes, f, _ in picks:
        desc = (f["project description"] or "-")[:120]
        L += [f"### {rid} ({rtype}, tier {tier})", "",
              f"- Opened (search date): {opened}; status: {f['status']}; issued: {f['issued date (workflow)'] or '-'}",
              f"- Location: {block_label(f['address (work location)'])}; parcel: {f['parcel ID'] or '-'}",
              f"- Description: {desc}",
              f"- Cost of construction: {f['cost of construction'] or '-'}; valuation calculator: {f['valuation calculator'] or '-'}; "
              f"legacy valuation: {f['legacy valuation (KIVA)'] or '-'}; fees paid: {f['fees paid total'] or '-'}",
              f"- Related records: {f['related records (rows)'] or '-'}; processing history: {f['processing status history'] or '-'}",
              f"- Square footage: {f['square footage'] or '-'}; dwelling units: {f['dwelling units'] or '-'}",
              f"- Page size: {nbytes / 1024:,.0f} KB raw", ""]

    L += ["## Empty, login-walled or truncated pages", ""]
    if problems or other:
        L += [f"- {rid}: {why}" for rid, why in problems]
        L += [f"- {rid}: {status} ({note})" for rid, status, note in other]
    else:
        L.append("None found.")
    L += ["", "## Stops and pauses", ""]
    L += [f"- {ts} {kind}: {detail}" for ts, kind, detail in halts] or ["None."]
    out = ROOT / "docs" / "ARCHIVE_CHECK.md"
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"wrote {out} ({n} pages)")


if __name__ == "__main__":
    main()
