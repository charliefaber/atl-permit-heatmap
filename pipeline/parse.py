"""Phase 1 step 1: parse the raw archive into tables. Reads data/raw only; no requests.

Outputs (data/parsed/):
  attributes.parquet       permit_attributes, the lossless long table
  accela_search.parquet    one row per tier-2 export row (de-duplicated by record number)
  accela_detail.parquet    normalized fields from each saved detail page
  opendata.parquet         normalized fields from the latest open-data snapshot
  inspections / fees / workflow / relationships .parquet
and logs/field_inventory.md.

Fails (exit 2) if any raw record type is missing from crosswalk.yaml, and prints them.

Run: .venv\\Scripts\\python.exe -m pipeline.parse [--workers N] [--limit N]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor

import pyarrow as pa
import pyarrow.parquet as pq

from . import classify
from .config import ROOT, load_config
from .sources import accela, opendata
from .sources.base import (ATTR_COLS, FEE_COLS, INSPECTION_COLS, PARSER_VERSION, REL_COLS,
                           WORKFLOW_COLS, attr, mdy)

PARSED = os.path.join(ROOT, "data", "parsed")
LOGS = os.path.join(ROOT, "logs")


def _write(name: str, rows: list[dict], cols: list[str] | None = None):
    os.makedirs(PARSED, exist_ok=True)
    if cols:
        rows = [{c: r.get(c) for c in cols} for r in rows]
    if not rows:
        tbl = pa.table({c: pa.array([], pa.string()) for c in (cols or ["empty"])})
    else:
        tbl = pa.Table.from_pylist(rows)
    tmp = os.path.join(PARSED, name + ".parquet.part")
    pq.write_table(tbl, tmp, compression="zstd")
    os.replace(tmp, os.path.join(PARSED, name + ".parquet"))
    return len(rows)


def _parse_one(args):
    raw, rid, path, status, updated = args
    try:
        out = accela.parse_archived_record(raw, rid, path)
        out["record"].update(capture_status=status, scraped_at=updated, detail_path=path,
                             parse_error=None)
        return out
    except Exception as e:  # keep going; the error is reported
        return {"record": {"source": "accela", "source_record_id": rid, "detail_path": path,
                           "capture_status": status, "parse_error": f"{type(e).__name__}: {e}"},
                "attributes": [], "fees": [], "inspections": [], "workflow": [], "related": []}


def parse_accela(raw: str, workers: int, limit: int | None):
    search = []
    attrs = []
    for r in accela.iter_search_rows(raw):
        rid = r["Record Number"]
        search.append({
            "source_record_id": rid, "search_date": mdy(r.get("Date")),
            "record_type_raw": r.get("Record Type") or None, "address_raw": r.get("Address") or None,
            "description": r.get("Description") or None, "permit_name": r.get("Permit Name") or None,
            "status": r.get("Status") or None, "short_notes": r.get("Short Notes") or None,
            "search_file": r["_file"]})
        for k, v in r.items():
            if k != "_file":
                attrs.append(attr("accela", rid, "search", "Search Results", k, v or None))
    recs = accela.checkpoint_records(raw)
    # newest capture per record (the checkpoint keeps one path per record already)
    jobs = [(raw, rid, path, status, updated) for rid, status, path, tier, updated in recs]
    if limit:
        jobs = jobs[:limit]
    details, tables = [], defaultdict(list)
    t0 = time.time()
    if workers > 1 and len(jobs) > 50:
        with ProcessPoolExecutor(max_workers=workers) as ex:
            results = ex.map(_parse_one, jobs, chunksize=16)
            for i, out in enumerate(results, 1):
                _collect(out, details, attrs, tables)
                if i % 5000 == 0:
                    print(f"  detail pages parsed: {i}/{len(jobs)} ({time.time() - t0:.0f}s)", flush=True)
    else:
        for job in jobs:
            _collect(_parse_one(job), details, attrs, tables)
    return search, details, attrs, tables


def _collect(out, details, attrs, tables):
    rec = out["record"]
    rec = {k: (json.dumps(v) if isinstance(v, list) else v) for k, v in rec.items()}
    details.append(rec)
    attrs.extend(out["attributes"])
    # supplemental inspection pages can repeat page-1 rows: keep one per inspection id
    seen = set()
    for row in out["inspections"]:
        key = (row["grid"], row["inspection_id"], row["date"], row["result"])
        if row["inspection_id"] and key in seen:
            continue
        seen.add(key)
        tables["inspections"].append(row)
    tables["fees"].extend(out["fees"])
    tables["workflow"].extend(out["workflow"])
    tables["relationships"].extend(out["related"])


def parse_opendata(raw: str):
    snap = opendata.latest_snapshot(raw)
    if not snap:
        return [], [], None
    recs, attrs = [], []
    for layer, ft in opendata.iter_features(snap):
        out = opendata.parse_feature(layer, ft)
        recs.append(out["record"])
        attrs.extend(out["attributes"])
    return recs, attrs, os.path.basename(snap)


def field_inventory(attrs: list[dict]) -> str:
    """Every distinct page.section.field_label with fill rate and example values.

    Values from people/contact sections are never shown, only counted."""
    recs_per_page: dict = defaultdict(set)
    stats: dict = defaultdict(lambda: {"records": set(), "filled": set(), "examples": Counter()})
    for a in attrs:
        key = (a["source"], a["page"], a["section"], a["field_label"])
        rid = a["source_record_id"]
        recs_per_page[(a["source"], a["page"])].add(rid)
        s = stats[key]
        s["records"].add(rid)
        v = a["field_value_raw"]
        if v not in (None, "", "--"):
            s["filled"].add(rid)
            if len(s["examples"]) < 200 or v in s["examples"]:
                s["examples"][v[:40]] += 1
    lines = ["# Field inventory", "",
             f"Generated by `pipeline/parse.py` (parser {PARSER_VERSION}). Every distinct "
             "`source / page / section / field_label` in `permit_attributes`. "
             "Fill rate = records with a non-empty value / records with that page. "
             "Examples are withheld for fields that can hold names or contact details.", ""]
    private = re.compile(r"\b(owner|licensed professional|applicant|contacts?|phone|e-?mail|fax|"
                         r"inspector|comments?|name|notes|by|_text|address|description)\b", re.I)
    cur = None
    for key in sorted(stats):
        src, page, section, label = key
        if (src, page) != cur:
            cur = (src, page)
            lines += ["", f"## {src} / {page} ({len(recs_per_page[cur]):,} records)", "",
                      "| Section | Field | Fill rate | Examples |", "|---|---|---|---|"]
        s = stats[key]
        n = len(recs_per_page[(src, page)])
        fill = len(s["filled"]) / n if n else 0
        if private.search(label) or "Related Contacts" in section or "Licensed" in section:
            ex = "(withheld)"
        else:
            ex = "; ".join(f"`{v}`" for v, _ in s["examples"].most_common(3)).replace("|", "/")
        lines.append(f"| {section} | {label} | {fill:.0%} | {ex} |")
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--limit", type=int, help="parse at most N detail pages (testing)")
    a = ap.parse_args(argv)
    cfg = load_config()
    t0 = time.time()
    search, details, attrs, tables = parse_accela(os.path.join(ROOT, cfg["paths"]["raw_accela"]),
                                                  a.workers, a.limit)
    print(f"accela: {len(search):,} search rows, {len(details):,} detail pages ({time.time() - t0:.0f}s)")
    od, od_attrs, snap = parse_opendata(os.path.join(ROOT, cfg["paths"]["raw_opendata"]))
    print(f"opendata: {len(od):,} features from snapshot {snap}")
    attrs.extend(od_attrs)

    # crosswalk coverage: the build fails on any unmapped raw type
    cw = classify.load()
    types = Counter()
    for r in search + details + od:
        t = r.get("record_type_raw")
        if t and not cw.known_type(t):
            types[t] += 1
    if types:
        print("UNMAPPED RECORD TYPES (add them to pipeline/crosswalk.yaml):", file=sys.stderr)
        for t, n in types.most_common():
            print(f"  {n:7d}  {t}", file=sys.stderr)
        return 2

    errs = [d for d in details if d.get("parse_error")]
    _write("accela_search", search)
    _write("accela_detail", details)
    _write("opendata", od)
    _write("attributes", attrs, ATTR_COLS)
    _write("inspections", tables["inspections"], INSPECTION_COLS)
    _write("fees", tables["fees"], FEE_COLS)
    _write("workflow", tables["workflow"], WORKFLOW_COLS)
    _write("relationships", tables["relationships"], REL_COLS)
    os.makedirs(LOGS, exist_ok=True)
    with open(os.path.join(LOGS, "field_inventory.md"), "w", encoding="utf-8") as f:
        f.write(field_inventory(attrs))
    with open(os.path.join(PARSED, "parse_meta.json"), "w", encoding="utf-8") as f:
        json.dump({"parser_version": PARSER_VERSION, "opendata_snapshot": snap,
                   "search_rows": len(search), "detail_pages": len(details),
                   "parse_errors": len(errs), "attributes": len(attrs),
                   "built": time.strftime("%Y-%m-%dT%H:%M:%S")}, f, indent=1)
    for e in errs[:20]:
        print("parse error:", e["source_record_id"], e["parse_error"], file=sys.stderr)
    print(f"attributes: {len(attrs):,} rows; parse errors: {len(errs)}; {time.time() - t0:.0f}s total")
    return 0


if __name__ == "__main__":
    sys.exit(main())
