"""Accela adapter: parses the raw archive only (data/raw/accela). Never makes requests.

Inputs
- search/{start}_{end}.csv.gz: tier-2 search exports (one row per record)
- detail/{id}[.{ts}].html.gz: fully expanded detail pages (the checkpoint names the current one)
- related|workflow|fees/{id}.{method}.json.gz: the AJAX responses saved with each page
- inspections/{id}.{grid}.p{n}.html.gz: inspection list pages 2+ (supplemental tiers)

Two passes over each detail page:
1. a generic walker that turns every label/value structure into `permit_attributes`
   rows, so unfamiliar fields are kept without code changes;
2. targeted extractors for the normalized fields and the related tables.
"""
from __future__ import annotations

import csv
import glob
import gzip
import io
import json
import os
import re
import sqlite3
from collections import defaultdict

import lxml.html

from .base import attr, mdy, money, number

SOURCE = "accela"
_WS = re.compile(r"\s+")
_SKIP = {"script", "style", "noscript", "input", "select", "option", "textarea", "img", "map",
         "button", "iframe"}
_BLOCK = {"div", "p", "br", "tr", "td", "th", "table", "h1", "h2", "h3", "h4", "li", "ul",
          "hr", "caption", "tbody", "nobr"}
# Page sections that are UI chrome, not record data.
_SKIP_SECTIONS = {"Attachments", "Custom Component"}
# Sections stored losslessly in their own tables (workflow, inspections) instead of
# permit_attributes: their free text would otherwise flood the field inventory.
_TABLE_SECTIONS = {"Processing Status", "Inspections"}


def clean(s: str | None) -> str:
    return _WS.sub(" ", (s or "").replace("\xa0", " ")).strip()


def _classes(el) -> str:
    return el.get("class") or ""


# ---------------------------------------------------------------- generic walker

def _grid_rows(table):
    """A table with <th> headers -> list of {header: cell text}. None if not a grid."""
    heads = None
    rows = []
    for tr in table.xpath("./tr|./tbody/tr|./thead/tr"):
        ths = tr.xpath("./th")
        if ths:
            heads = [clean(th.text_content()) for th in ths]
            continue
        if heads is None:
            continue
        cls = _classes(tr)
        if "ACA_Table_Pages" in cls:      # pager row
            continue
        tds = tr.xpath("./td")
        if len(tds) != len(heads):        # footer rows (totals) are not data rows
            continue
        rows.append({h or f"col{i}": clean(td.text_content()) for i, (h, td) in
                     enumerate(zip(heads, tds))})
    return rows if heads is not None else None


def _tokens(el, out):
    tag = el.tag if isinstance(el.tag, str) else ""
    if tag in _SKIP:
        return
    cls = _classes(el)
    if "ACA_Hide" in cls.split() or "ACA_Table_Pages" in cls:
        return
    if tag == "table" and el.xpath("./tr/th|./tbody/tr/th|./thead/tr/th"):
        rows = _grid_rows(el)
        if rows is not None:
            out.append(("table", rows))
            return
    if "MoreDetail_ItemTitle" in cls:
        out.append(("sub", clean(el.text_content())))
        return
    if "MoreDetail_BlockTitle" in cls:
        out.append(("block", clean(el.text_content())))
        return
    if tag in ("h1", "h2") or "ACA_SmLabelBolder" in cls or "ACA_Comments" in cls:
        t = clean(el.text_content())
        if t:
            out.append(("label", t))
        return
    if tag in _BLOCK:
        out.append(("br", None))
    if el.text:
        out.append(("text", el.text))
    for ch in el:
        _tokens(ch, out)
        if ch.tail:
            out.append(("text", ch.tail))
    if tag in _BLOCK:
        out.append(("br", None))


_LABEL_RE = re.compile(r"^([A-Za-z][A-Za-z0-9 #/&().'\-?]{0,60}?)\s*:\s*(.*)$")


def walk_section(el, section: str, rid: str, page: str = "detail") -> list[dict]:
    """Every label/value pair in one page section, as permit_attributes rows."""
    toks: list = []
    _tokens(el, toks)
    rows: list[dict] = []
    block = sub = None
    label = None
    values: list[str] = []
    line: list[str] = []

    def sect():
        return "/".join(x for x in (section, block, sub) if x)

    # item numbering: a section's rows start again whenever its first label recurs, so
    # fields of one table row share an item number even when some fields are missing
    rowstate: dict = {}

    def emit(lbl, val):
        s = sect()
        st = rowstate.setdefault(s, {"first": lbl, "row": 0, "seen": set()})
        if lbl in st["seen"]:
            st["row"] += 1
            st["seen"] = set()
        elif lbl == st["first"] and st["seen"]:
            st["row"] += 1
            st["seen"] = set()
        st["seen"].add(lbl)
        rows.append(attr(SOURCE, rid, page, s, lbl, val, st["row"]))

    def flush_label():
        nonlocal label, values
        if label is not None:
            emit(label, " | ".join(v for v in values if v) or None)
        label, values = None, []

    def take_line(t):
        nonlocal label
        if not t:
            return
        t = re.sub(r"^\d+\)\s*", "", t)
        m = _LABEL_RE.match(t)
        if m and not re.fullmatch(r"[\d/ :APM]+", m.group(1)):
            if m.group(2):
                if label is not None and values:
                    flush_label()
                if label is not None:          # "Label:" then "Sub:value" -> keep both
                    values.append(t)
                else:
                    emit(m.group(1).strip(), m.group(2).strip())
            else:
                flush_label()
                label = m.group(1).strip()
            return
        if label is not None:
            values.append(t)
        else:
            emit("_text", t)

    def end_line():
        nonlocal line
        take_line(clean("".join(line)))
        line = []

    for kind, val in toks:
        if kind == "text":
            line.append(val)
            continue
        end_line()
        if kind == "label":
            flush_label()
            label = val.rstrip(":").strip() or val
        elif kind in ("block", "sub"):
            flush_label()
            if kind == "block":
                block, sub = val, None
            else:
                sub = val
        elif kind == "table":
            flush_label()
            for i, r in enumerate(val):
                for h, v in r.items():
                    rows.append(attr(SOURCE, rid, page, sect(), h, v or None, i))
    end_line()
    flush_label()
    return rows


def section_elements(doc):
    """(title, element) for every titled section of the detail page."""
    out = []
    for sp in doc.xpath('//span[contains(@id,"_lblSectionTitle") and not(contains(@id,"sub_label"))]'):
        title = clean(sp.text_content())
        if not title or title in _SKIP_SECTIONS:
            continue
        # the section container is the nearest ancestor div whose id starts with divX
        box = None
        for anc in sp.iterancestors("div"):
            i = anc.get("id") or ""
            if re.search(r"PlaceHolderMain_div[A-Za-z0-9]+$", i):
                box = anc
                break
        if box is not None:
            out.append((title, box))
    return out


# ---------------------------------------------------------------- targeted extractors

def _by_id(doc, suffix):
    r = doc.xpath(f'//*[substring(@id, string-length(@id) - {len(suffix) - 1}) = "{suffix}"]')
    return r[0] if r else None


def _lines(el) -> list[str]:
    toks: list = []
    _tokens(el, toks)
    out, cur = [], []
    for k, v in toks:
        if k == "text":
            cur.append(v)
        else:
            t = clean("".join(cur))
            if t:
                out.append(t)
            cur = []
            if k in ("label", "sub", "block") and v:
                out.append(v)
    t = clean("".join(cur))
    if t:
        out.append(t)
    return out


def _detail_blocks(doc) -> dict[str, list[str]]:
    """Record Details blocks: 'Owner' -> its text lines, etc."""
    out: dict[str, list[str]] = {}
    tbl = _by_id(doc, "PermitDetailList1_TBPermitDetailTest")
    if tbl is None:
        return out
    for h1 in tbl.xpath(".//h1"):
        name = clean(h1.text_content()).rstrip(":")
        val = h1.getnext()
        if not name or val is None:
            continue
        out.setdefault(name, _lines(val))
    return out


_PHONE = re.compile(r"(?:Phone|Fax)\s*\d?:?", re.I)


def _people(blocks: dict) -> dict:
    p = {"owner_name": None, "applicant_name": None, "contractor_name": None,
         "contractor_license": None}
    own = blocks.get("Owner")
    if own:
        p["owner_name"] = clean(own[0].rstrip("*"))
    app = blocks.get("Applicant")
    if app:
        p["applicant_name"] = clean(app[0].rstrip("*"))
    lic = blocks.get("Licensed Professional")
    if lic:
        lines = [l for l in lic if not _PHONE.match(l) and not re.fullmatch(r"[\d\-() .]+", l)]
        names = lines[:1] + [l for l in lines[1:2] if not l[:1].isdigit()]
        p["contractor_name"] = " / ".join(names) if names else None
        for l in reversed(lines):
            if re.search(r"[A-Z]{2,}\d{3,}", l):
                p["contractor_license"] = l
                break
    return p


def _description(blocks: dict) -> str | None:
    d = blocks.get("Project Description")
    return " ".join(d) if d else None


def _work_location(doc) -> list[str]:
    tbl = _by_id(doc, "workLocation_TBPermitDetailTest")
    if tbl is None:
        return []
    out = []
    for blk in tbl.xpath('.//span[contains(@class,"ACA_SmLabel")]'):
        t = clean(blk.text_content()).rstrip("*").strip()
        if t:
            out.append(t)
    return out


def _parcel(doc) -> str | None:
    el = _by_id(doc, "PermitDetailList1_palParceList")
    if el is None:
        return None
    m = re.search(r"Parcel Number:\s*([^*\n]+?)\s*(?:\*|Block:|$)", clean(el.text_content()))
    return m.group(1).strip() if m and m.group(1).strip() not in ("", "--") else None


def _valuation_calc(doc) -> dict:
    out = {"valuation_calculated": None, "occupancy_group": None, "construction_type": None}
    tot = doc.xpath('//span[contains(@id,"lblValulationCalculatorTotalJobValue")]')
    if tot:
        out["valuation_calculated"] = money(clean(tot[0].text_content()))
    occ = doc.xpath('//span[contains(@id,"gdvValuationCalculatorList") and contains(@id,"lblOccupancy")]')
    typ = doc.xpath('//span[contains(@id,"gdvValuationCalculatorList") and contains(@id,"lblUnitType")]')
    if occ:
        out["occupancy_group"] = "; ".join(sorted({clean(o.text_content()) for o in occ if clean(o.text_content())})) or None
    if typ:
        out["construction_type"] = "; ".join(sorted({clean(t.text_content()) for t in typ if clean(t.text_content())})) or None
    return out


def _fees(doc, rid) -> tuple[list[dict], float | None]:
    rows = []
    seq = 0
    for tbl in doc.xpath('//table[contains(@class,"FeeList")]'):
        cap = clean(" ".join(tbl.xpath("./caption//text()"))).lower()
        paid = "paid" in cap and "unpaid" not in cap and "not paid" not in cap
        for r in _grid_rows(tbl) or []:
            amt = money(r.get("Amount"))
            if amt is None:
                continue
            rows.append({"source": SOURCE, "source_record_id": rid, "paid": paid,
                         "item": r.get("Invoice Number") or r.get("Fees") or None,
                         "amount": amt, "date": mdy(r.get("Date")), "seq": seq})
            seq += 1
    total = None
    m = re.search(r"Total paid fees:\s*\$?([\d,]+(?:\.\d+)?)", clean(doc.text_content()))
    if m:
        total = money(m.group(1))
    return rows, total


def fees_from_json(body: str, paid: bool, rid: str) -> list[dict]:
    """Fee rows from a saved DisplayFeePaid/DisplayFeeNoPaid response."""
    try:
        d = json.loads(body).get("d") or ""
    except (ValueError, AttributeError):
        return []
    if not d.strip():
        return []
    doc = lxml.html.fromstring(f"<div>{d}</div>")
    rows = []
    for tbl in doc.xpath('//table'):
        for i, r in enumerate(_grid_rows(tbl) or []):
            amt = money(r.get("Amount"))
            if amt is not None:
                rows.append({"source": SOURCE, "source_record_id": rid, "paid": paid,
                             "item": r.get("Invoice Number"), "amount": amt,
                             "date": mdy(r.get("Date")), "seq": i})
    return rows


_INSP_TYPE = re.compile(r"^(.*?)\s*\((\d+)\)\s*$")
_RESULT_BY = re.compile(r"Result by:\s*(.*?)\s+on\s+(\d{1,2}/\d{1,2}/\d{4})", re.I)


def inspections_from(doc, rid, page_no=1) -> list[dict]:
    rows = []
    for tbl in doc.xpath('//table[contains(@id,"InspectionList_gvList")]'):
        grid = re.sub(r".*InspectionList_", "", tbl.get("id"))
        for seq, tr in enumerate(tbl.xpath('.//tr[contains(@class,"InspectionListRow")]')):
            cell = tr.xpath('.//td[contains(@class,"ACA_Width45em")]')
            spans = [clean(s.text_content()) for s in (cell[0] if cell else tr).xpath("./span")]
            spans = [s for s in spans if s]
            text = clean((cell[0] if cell else tr).text_content())
            result = itype = iid = None
            for s in spans:
                m = _INSP_TYPE.match(s)
                if m and itype is None:
                    itype, iid = m.group(1), m.group(2)
                elif not s.lower().startswith(("result by", "scheduled", "tbd")) and result is None and itype is None:
                    result = s
            m = _RESULT_BY.search(text)
            dt = mdy(m.group(2)) if m else mdy(text)
            rows.append({"source": SOURCE, "source_record_id": rid, "grid": grid,
                         "inspection_type": itype, "inspection_id": iid, "result": result,
                         "date": dt, "inspector": m.group(1) if m else None,
                         "page": page_no, "seq": seq})
    return rows


_MARKED = re.compile(r"Marked as\s+(.*?)\s+on\s+(\d{1,2}/\d{1,2}/\d{4})(?:\s+by\s+(.*?))?\s*(?:Comment:\s*(.*))?$")
_DUE = re.compile(r"Due on\s+(\d{1,2}/\d{1,2}/\d{4})?,?\s*assigned to\s*(.*?)\s*(?=Marked as|$)")


def _workflow(doc, rid) -> list[dict]:
    box = _by_id(doc, "divProcessStatus")
    if box is None:
        return []
    rows: list[dict] = []
    seen = set()
    task = None
    for td in box.xpath('.//td[contains(@class,"ACA_ALeft")] | .//span[contains(@class,"ACA_Comments")]'):
        if "ACA_Comments" in _classes(td):
            # comment text sits in the next row's span
            nxt = td.xpath("following::span[normalize-space()][1]")
            if rows and nxt and not rows[-1]["comment"]:
                rows[-1]["comment"] = clean(nxt[0].text_content())
            continue
        t = clean(td.text_content())
        if not t:
            continue
        if t.startswith("Comment:"):
            if rows and not rows[-1]["comment"]:
                rows[-1]["comment"] = t[len("Comment:"):].strip() or None
            continue
        if not t.startswith(("Due on", "Marked as")):
            task = t
            continue
        for part in re.split(r"(?=Due on \d)", t):
            part = part.strip()
            if not part:
                continue
            m = _MARKED.search(part)
            d = _DUE.search(part)
            row = {"source": SOURCE, "source_record_id": rid, "task": task,
                   "status": m.group(1) if m else None,
                   "date": mdy(m.group(2)) if m else None,
                   "due_date": mdy(d.group(1)) if d and d.group(1) else None,
                   "assigned_to": d.group(2) if d else None,
                   "by": (m.group(3) or None) if m else None,
                   "comment": (m.group(4) or None) if m else None}
            key = (task, row["status"], row["date"], row["by"], row["due_date"])
            if key in seen:          # legacy pages repeat the same history row
                continue
            seen.add(key)
            row["seq"] = len(rows)
            rows.append(row)
    return rows


def kiva_quantities(attrs) -> list[dict]:
    """Legacy (KIVA) quantity rows from the Application Information Table."""
    by: dict = {}
    for a in attrs:
        if a["section"].endswith("Application Information Table"):
            by.setdefault((a["section"], a["item"]), {})[a["field_label"]] = a["field_value_raw"]
    return [r for r in by.values() if "Group Code" in r]


def _kiva(attrs) -> dict:
    out = {"units_added": None, "units_removed": None, "valuation_kiva": None}
    for r in kiva_quantities(attrs):
        g = (r.get("Group Code") or "").upper() + " " + (r.get("Detail Code") or "").upper()
        n = number(r.get("Number"))
        v = money(r.get("Value"))
        if "DWELLING UNIT" in g and n is not None:
            if "LOST" in g and "GAINED" not in g:
                out["units_removed"] = n
            elif n >= 0:
                out["units_added"] = n
            else:
                out["units_removed"] = -n
        if "VALUATION" in g:
            out["valuation_kiva"] = v if v else None
    return out


def related_from_html(fragment_doc, rid) -> list[dict]:
    rows = []
    tbl = fragment_doc.xpath('//table[@id="tableCapTreeList"]')
    if not tbl:
        return rows
    me_depth = None
    items = []
    for tr in tbl[0].xpath(".//tr[@id]"):
        tid = tr.get("id")
        if not re.search(r"_\d{3}$", tid):
            continue
        depth = len(re.findall(r"_\d{3}", tid))
        tds = [clean(td.text_content()) for td in tr.xpath("./td")]
        tds = [t for t in tds if t != ""]
        if not tds:
            continue
        num = next((t for t in tds if re.match(r"^[A-Z0-9]+-[\w-]+$", t)), tds[0])
        rest = [t for t in tds if t != num and t != "View"]
        items.append((tid, depth, num, rest, "ACA_RelatedCap_Highlight" in _classes(tr)))
        if "ACA_RelatedCap_Highlight" in _classes(tr):
            me_depth = (tid, depth)
    for tid, depth, num, rest, me in items:
        if me or num == rid:
            continue
        rel = "related"
        if me_depth:
            if me_depth[0].startswith(tid + "_") or (me_depth[0].startswith(tid) and depth < me_depth[1]):
                rel = "parent" if depth == me_depth[1] - 1 else "ancestor"
            elif tid.startswith(me_depth[0] + "_"):
                rel = "child" if depth == me_depth[1] + 1 else "descendant"
            else:
                rel = "sibling" if depth == me_depth[1] else "related"
        date_ = next((mdy(t) for t in rest if mdy(t)), None)
        txt = [t for t in rest if not mdy(t)]
        rows.append({"source": SOURCE, "source_record_id": rid, "related_record_id": num,
                     "relation": rel, "related_type": txt[0] if txt else None,
                     "related_name": txt[1] if len(txt) > 1 else None,
                     "related_date": date_, "depth": depth})
    return rows


def related_from_json(body: str, rid: str) -> list[dict]:
    try:
        d = json.loads(body).get("d") or ""
    except (ValueError, AttributeError):
        return []
    if not d.strip():
        return []
    return related_from_html(lxml.html.fromstring(f"<div>{d}</div>"), rid)


# ---------------------------------------------------------------- page parse

def _first(attrs, pattern, sections=None):
    rx = re.compile(pattern, re.I)
    for a in attrs:
        if a["field_value_raw"] and rx.search(a["field_label"]) and (
                sections is None or re.search(sections, a["section"], re.I)):
            return a["field_value_raw"]
    return None


def parse_detail(html: str, rid: str) -> dict:
    """Parse one archived detail page into attributes, normalized fields and tables."""
    doc = lxml.html.fromstring(html)
    attrs: list[dict] = []
    hdr = {k: _by_id(doc, k) for k in ("PlaceHolderMain_lblPermitNumber", "PlaceHolderMain_lblPermitType",
                                       "PlaceHolderMain_lblRecordStatus")}
    num = clean(hdr["PlaceHolderMain_lblPermitNumber"].text_content()) if hdr["PlaceHolderMain_lblPermitNumber"] is not None else None
    rtype = clean(hdr["PlaceHolderMain_lblPermitType"].text_content()) if hdr["PlaceHolderMain_lblPermitType"] is not None else None
    status = clean(hdr["PlaceHolderMain_lblRecordStatus"].text_content()) if hdr["PlaceHolderMain_lblRecordStatus"] is not None else None
    for lbl, v in (("Record Number", num), ("Record Type", rtype), ("Record Status", status)):
        attrs.append(attr(SOURCE, rid, "detail", "Header", lbl, v))
    for title, box in section_elements(doc):
        if title in _TABLE_SECTIONS:
            continue
        attrs.extend(walk_section(box, title, rid))

    blocks = _detail_blocks(doc)
    addrs = _work_location(doc)
    vc = _valuation_calc(doc)
    fees, fee_total = _fees(doc, rid)
    insp = inspections_from(doc, rid)
    wf = _workflow(doc, rid)
    rel = related_from_html(doc, rid)

    more = r"^Record Details"
    kv = _kiva(attrs)
    rec = {
        "source": SOURCE, "source_record_id": rid,
        "record_number_on_page": num, "record_type_raw": rtype, "status": status,
        "address_raw": addrs[0] if addrs else None,
        "addresses_raw": addrs,
        "description": _description(blocks),
        "parcel_id": _parcel(doc),
        "valuation_declared": money(_first(attrs, r"^(cost of construction|job value|declared value|construction cost|total valuation|valuation)\b", more)) or kv["valuation_kiva"],
        "valuation_calculated": vc["valuation_calculated"] or money(_first(attrs, r"^(adjusted calculated value|valuation calculator value)$", more)),
        "units_added": kv["units_added"],
        "units_removed": kv["units_removed"],
        "occupancy_group": vc["occupancy_group"],
        "construction_type": vc["construction_type"] or _first(attrs, r"construction type", more),
        "dwelling_units": number(_first(attrs, r"^(housing units|dwelling units|number of units|units)\b", more)),
        "buildings": number(_first(attrs, r"^(number of buildings|buildings)\b", more)),
        "sq_ft": number(_first(attrs, r"square f(oo|ee)t(age)?|sq\.? ?ft", more)),
        "stories": number(_first(attrs, r"stories|number of floors", more)),
        "scope_code": _first(attrs, r"^scope code", more),
        "fees_total": fee_total if fee_total is not None else (
            sum(f["amount"] for f in fees if f["paid"]) if fees else None),
        # the fee grid is paged (5 rows); only its first page is in the archive
        "fee_rows_complete": None if fee_total is None else
            abs(sum(f["amount"] for f in fees if f["paid"]) - fee_total) < 0.01,
        **_people(blocks),
    }
    return {"record": rec, "attributes": attrs, "fees": fees, "inspections": insp,
            "workflow": wf, "related": rel}


def parse_inspection_page(body: str, rid: str, page_no: int) -> list[dict]:
    """A saved inspection-list postback (UpdatePanel delta or HTML)."""
    # UpdatePanel deltas are 'len|type|id|content|' records; the HTML is inside.
    i = body.find("<")
    if i < 0:
        return []
    return inspections_from(lxml.html.fromstring(body[i:]), rid, page_no)


# ---------------------------------------------------------------- archive readers

def _open(path):
    with gzip.open(path, "rt", encoding="utf-8", errors="replace") as f:
        return f.read()


def iter_search_rows(raw: str):
    """Every tier-2 export row, newest window first, de-duplicated by record number."""
    seen = set()
    for path in sorted(glob.glob(os.path.join(raw, "search", "*.csv.gz")), reverse=True):
        text = _open(path).lstrip("﻿")
        for r in csv.DictReader(io.StringIO(text)):
            rid = (r.get("Record Number") or "").strip()
            if not rid or rid in seen:
                continue
            seen.add(rid)
            yield {**{k.strip(): (v or "").strip() for k, v in r.items() if k}, "_file": os.path.basename(path)}


def checkpoint_records(raw: str) -> list[tuple]:
    """(record_id, status, path, tier, updated_at) for every record with a saved page."""
    db = os.path.join(raw, "checkpoint.sqlite")
    if not os.path.exists(db):
        return []
    uri = "file:" + db.replace("\\", "/") + "?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=30)
    try:
        return con.execute(
            "SELECT record_id, status, path, tier, updated_at FROM records "
            "WHERE path IS NOT NULL AND status IN ('done','incomplete')").fetchall()
    finally:
        con.close()


def side_files(raw: str, rid: str) -> dict[str, list[str]]:
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", rid)
    out = {}
    for kind in ("related", "workflow", "fees", "inspections"):
        out[kind] = sorted(glob.glob(os.path.join(raw, kind, glob.escape(safe) + ".*")))
    return out


def parse_archived_record(raw: str, rid: str, rel_path: str) -> dict:
    """Detail page plus its side files. The page DOM is primary; side files fill gaps."""
    out = parse_detail(_open(os.path.join(raw, rel_path)), rid)
    sf = side_files(raw, rid)
    if not out["related"]:
        for p in sf["related"]:
            out["related"] = related_from_json(_open(p), rid) or out["related"]
    if not out["fees"]:
        for p in sf["fees"]:
            out["fees"].extend(fees_from_json(_open(p), "NoPaid" not in p, rid))
    for p in sf["inspections"]:
        m = re.search(r"\.(gvList\w+)\.p(\d+)\.html\.gz$", p)
        if m:
            out["inspections"].extend(parse_inspection_page(_open(p), rid, int(m.group(2))))
    out["record"]["supplemental_files"] = sum(len(v) for v in sf.values())
    return out
