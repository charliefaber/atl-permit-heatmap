"""Make a public-safe test fixture from an archived Accela detail page.

The repo is public, so fixtures must not carry people's names, phone numbers, emails,
free-text comments or full residential house numbers. This script:
1. parses the page with the real parser and collects every people/contact string
   (owner, applicant, licensed professional, related contacts, workflow and
   inspection staff), plus workflow comments;
2. replaces them in the raw HTML; strips scripts, view state and phone/email patterns;
   floors the work-location house number to its hundred block;
3. re-parses the result and refuses to write it if any collected string survives.

Usage (from the repo root):
  .venv\\Scripts\\python.exe -m tests.fixtures.redact <record_id> <page.html[.gz]> [side files...]
Side files (related/fees JSON, inspection pages) are redacted with the same string list.
"""
from __future__ import annotations

import gzip
import html
import json
import os
import re
import sys

from pipeline.sources import accela

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "accela")
PHONE = re.compile(r"(?<!\d)(?:\(?\d{3}\)?[\s.\-]?\d{3}[\s.\-]?\d{4})(?!\d)")
EMAIL = re.compile(r"[\w.+\-]+@[\w\-]+\.[\w.\-]+")
SKIP = {"TBD", "N/A", "NA", ""}
# words in owner names that are not identifying (and would break the page if removed)
COMMON = {"LLC", "INC", "CORP", "TRUST", "TRUSTEE", "PROPERTIES", "PROPERTY", "HOLDINGS",
          "PARTNERS", "PARTNERSHIP", "GROUP", "COMPANY", "ESTATE", "INVESTMENTS", "HOMES",
          "HOUSING", "ATLANTA", "CITY", "COUNTY", "GEORGIA", "STATE", "AUTHORITY", "DEVELOPMENT",
          "CHURCH", "BAPTIST", "UNITED", "METHODIST", "SCHOOL", "BOARD", "EDUCATION", "LIMITED",
          "REDACTED", "FAMILY", "LIVING", "REVOCABLE", "APARTMENTS", "MANAGEMENT", "REALTY",
          "CAPITAL", "FUND", "VENTURES", "ASSOCIATES", "ASSOCIATION", "HOME", "PEACHTREE",
          "NORTH", "SOUTH", "EAST", "WEST", "AMERICAN", "NATIONAL", "BANK", "THE", "AND",
          "EXTR", "MART", "AMERICAS", "CONSTRUCTION", "BUILDERS", "BUILDING", "CONTRACTING",
          "CONTRACTORS", "SERVICES", "SERVICE", "DESIGN", "DESIGNS", "ARCHITECTS", "ARCHITECTURE",
          "ENGINEERING", "ELECTRIC", "ELECTRICAL", "PLUMBING", "MECHANICAL", "HEATING", "COOLING",
          "ROOFING", "RENOVATIONS", "REMODELING", "SOLUTIONS", "ENTERPRISES", "INTERIORS",
          "SYSTEMS", "GENERAL", "CONT", "ARCH", "CIVIL", "PAYOR"}


def _read(p):
    with (gzip.open(p, "rt", encoding="utf-8", errors="replace") if p.endswith(".gz")
          else open(p, encoding="utf-8", errors="replace")) as f:
        return f.read()


def sensitive_strings(out: dict) -> tuple[set[str], set[str]]:
    """(names and contact lines, comment texts) found by the parser."""
    names: set[str] = set()
    comments: set[str] = set()
    for a in out["attributes"]:
        sec, lbl, v = a["section"], a["field_label"], a["field_value_raw"] or ""
        if lbl in ("Licensed Professional", "Owner", "Applicant") or "Related Contacts" in sec \
                or lbl in ("Home Phone", "Mobile Phone", "Work Phone", "EMAIL", "E-mail", "Fax"):
            for part in v.split(" | "):
                names.add(part.strip().rstrip("*").strip())
    for w in out["workflow"]:
        for k in ("by", "assigned_to"):
            if w.get(k):
                names.add(w[k].strip())
        if w.get("comment"):
            comments.add(w["comment"])
    for i in out["inspections"]:
        if i.get("inspector"):
            names.add(i["inspector"].strip())
    rec = out["record"]
    for k in ("owner_name", "applicant_name", "contractor_name", "contractor_license"):
        if rec.get(k):
            for part in rec[k].split(" / "):
                names.add(part.strip())
    names = {n for n in names if len(n) >= 3 and n.upper() not in SKIP}
    # surnames of owners/applicants also appear inside project names ("SMITH RESIDENCE")
    addr = " ".join(rec.get("addresses_raw") or []).upper()
    # never redact words the page itself uses as labels or headings ("Cost of Construction")
    protected = {w.upper() for a in out["attributes"] for w in
                 re.findall(r"[A-Za-z]+", f"{a['section']} {a['field_label']}")}
    protected |= {w.upper() for w in re.findall(r"[A-Za-z]+", rec.get("record_type_raw") or "")}
    protected |= COMMON
    addr += " " + " ".join(protected)
    for k in ("owner_name", "applicant_name"):
        for tok in re.findall(r"[A-Za-z][A-Za-z'\-]{3,}", rec.get(k) or ""):
            if tok.upper() not in COMMON and tok.upper() not in addr:
                names.add(tok)
    for a in out["attributes"]:
        if a["field_label"] in ("Owner", "Applicant", "Licensed Professional") and a["field_value_raw"]:
            lines = a["field_value_raw"].split(" | ")
            # person-name lines: owner/applicant lines without digits; the professional's first line
            cand = lines[:1] if a["field_label"] == "Licensed Professional" else lines
            for line in cand:
                line = re.sub(r"^\d\)\s*", "", line)
                if re.search(r"\d", line):
                    continue
                for tok in re.findall(r"[A-Za-z][A-Za-z'\-]{3,}", line):
                    if tok.upper() not in COMMON and tok.upper() not in addr:
                        names.add(tok)
    return names, comments


_GAP = r"(?:\s|&nbsp;|&#160;|\xa0|<[^>]{0,80}>)+"


def _pattern(s: str) -> str:
    """Regex for a string as it may sit in HTML: any whitespace, &nbsp; or short tags
    between its words, and HTML-escaped characters."""
    words = ["(?:&amp;|&)".join(re.escape(html.escape(part, quote=False)) for part in w.split("&"))
             for w in s.split()]
    return r"(?<![A-Za-z0-9])" + _GAP.join(words) + r"(?![A-Za-z0-9])"


def _sub_all(text: str, strings, repl: str) -> str:
    for s in sorted(strings, key=len, reverse=True):
        if s.strip():
            text = re.sub(_pattern(s), repl, text, flags=re.I)
    return text


def redact_text(text: str, names, comments, address_pairs) -> str:
    text = re.sub(r"<script\b.*?</script>", "", text, flags=re.S | re.I)
    text = re.sub(r'(name="__(VIEWSTATE|EVENTVALIDATION|VIEWSTATEGENERATOR)"[^>]*value=")[^"]*"',
                  r'\1"', text)
    text = re.sub(r'(id="__(VIEWSTATE|EVENTVALIDATION)"[^>]*value=")[^"]*"', r'\1"', text)
    text = _sub_all(text, comments, "[comment redacted]")
    # comments are often cut differently in the DOM; also drop each comment's first 40 chars
    text = _sub_all(text, {c[:40] for c in comments if len(c) >= 40}, "[comment redacted]")
    text = _sub_all(text, names, "REDACTED")
    for full, block in address_pairs:
        text = re.sub(r"(?<![0-9])" + re.escape(full) + r"(?![0-9A-Za-z])", block, text, flags=re.I)
    # structural patterns, for names the page-1 parse could not see (e.g. inspection pages 2+)
    text = re.sub(r"(Result by:\s*)([^<]*?)(\s+on\s+\d)", r"\1REDACTED\3", text)
    text = re.sub(r"(assigned to\s*<span>)([^<]*)(</span>)", r"\1REDACTED\3", text)
    text = re.sub(r"(\bby\s*<span>)([^<]*)(</span>)", r"\1REDACTED\3", text)
    text = EMAIL.sub("redacted@example.invalid", text)
    text = PHONE.sub("000-000-0000", text)
    return text


def redact(rid: str, page: str, side: list[str]) -> list[str]:
    raw = _read(page)
    out = accela.parse_detail(raw, rid)
    names, comments = sensitive_strings(out)
    pairs = []
    # house numbers quoted in the description ("... AKA 2713 ...") are floored too
    for m in re.finditer(r"(?<![\d$,.])(\d{2,5})\s+([A-Za-z][A-Za-z']+)", out["record"]["description"] or ""):
        if int(m.group(1)) >= 100 and not re.match(r"(?i)sq|square|sf|ft|feet|unit|stor|lf|amp|gal", m.group(2)):
            pairs.append((f"{m.group(1)} {m.group(2)}", f"{int(m.group(1)) // 100 * 100} {m.group(2)}"))
    for m in re.finditer(r"\b(?:AKA|aka)\s+(\d{3,5})\b", out["record"]["description"] or ""):
        pairs.append((m.group(0), m.group(0).replace(m.group(1), str(int(m.group(1)) // 100 * 100))))
    for a in out["record"]["addresses_raw"] or []:
        m = re.match(r"(\d+)\s+(.+)", a)
        if m:
            pairs.append((f"{m.group(1)} {m.group(2)}", f"{int(m.group(1)) // 100 * 100} {m.group(2)}"))
    red = redact_text(raw, names, comments, pairs)
    # verify: nothing collected survives, in the page or in a re-parse
    check = accela.parse_detail(red, rid)
    left = [n for n in names if re.search(_pattern(n), red, re.I)]
    left += [m.group(0) for m in EMAIL.finditer(red) if "example.invalid" not in m.group(0)]
    n2, _ = sensitive_strings(check)
    left += [n for n in n2 if n not in ("REDACTED",) and "REDACTED" not in n
             and not re.fullmatch(r"[\d\- ]+|000-000-0000|redacted@example\.invalid", n)]
    if left:
        raise SystemExit(f"{rid}: redaction incomplete, refusing to write: {sorted(set(left))[:10]}")
    os.makedirs(OUT, exist_ok=True)
    written = []
    dst = os.path.join(OUT, f"{rid}.html.gz")
    with gzip.open(dst, "wt", encoding="utf-8") as f:
        f.write(red)
    written.append(dst)
    for p in side:
        body = _read(p)
        if ".json" in p:   # AJAX responses: redact the HTML inside the JSON string
            j = json.loads(body)
            j["d"] = redact_text(j.get("d") or "", names, comments, pairs)
            body = json.dumps(j)
        else:
            body = redact_text(body, names, comments, pairs)
        if any(re.search(_pattern(n), json.loads(body).get("d", "") if ".json" in p else body, re.I)
               for n in names):
            raise SystemExit(f"{rid}: redaction incomplete in {p}")
        kind = os.path.basename(os.path.dirname(p))
        name = os.path.basename(p)
        if not name.endswith(".gz"):
            name += ".gz"
        d = os.path.join(OUT, kind)
        os.makedirs(d, exist_ok=True)
        with gzip.open(os.path.join(d, name), "wt", encoding="utf-8") as f:
            f.write(body)
        written.append(os.path.join(d, name))
    return written


if __name__ == "__main__":
    rid, page, *side = sys.argv[1:]
    for w in redact(rid, page, side):
        print("wrote", os.path.relpath(w))
