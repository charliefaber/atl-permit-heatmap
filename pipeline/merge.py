"""Phase 1 step 2: merge the parsed sources into one normalized `permits` table.

Reads data/parsed/*.parquet (from parse.py), writes:
  data/permits.parquet        the wide normalized table, one row per record
  data/permits.duckdb         permits + permit_attributes + inspections, fees, workflow,
                              relationships
  logs/merge_report.md        match rates, conflicts, exclusions, decisions
  logs/value_review.md        suspect values for manual review

Run: .venv\\Scripts\\python.exe -m pipeline.merge [--no-census]
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import statistics
import sys
import time
from collections import Counter, defaultdict
from datetime import date

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from . import classify, geocode
from .config import ROOT, load_config
from .sources.base import PARSER_VERSION

PARSED = os.path.join(ROOT, "data", "parsed")
LOGS = os.path.join(ROOT, "logs")
SCORABLE_KINDS = {"building", "trade", "site", "sign"}
ATL_BBOX = (33.50, 34.05, -84.75, -84.20)   # lat min/max, lon min/max: sanity check only

PERMIT_COLS = [
    # identity and provenance
    "source", "source_record_id", "legacy_record_id", "record_type_raw", "record_subtype_raw",
    "parser_version", "scraped_at", "in_accela_search", "has_detail", "in_opendata",
    "capture_status",
    # classification
    "kind", "category", "category_base", "work_class", "occupancy_class", "use_type",
    "construction_type", "occupancy_group", "scope_tags", "classified_by",
    # values
    "valuation_declared", "valuation_declared_2026usd", "valuation_calculated",
    "valuation_calculated_2026usd", "fees_total", "fees_total_2026usd", "valuation",
    "valuation_2026usd", "valuation_source", "value_for_metrics_2026usd",
    # size and units
    "dwelling_units", "units_added", "units_removed", "sq_ft", "stories", "buildings",
    # dates
    "applied", "accepted", "issued", "first_inspection", "finaled", "expired",
    "days_to_issue", "days_to_final", "search_date", "event_date", "event_date_source",
    # status
    "status", "status_verdict", "status_history", "counted", "excluded_reason",
    # location
    "address_raw", "address_norm", "block_label", "house_number", "parcel_id", "lat", "lon",
    "geocode_quality", "in_city", "h3_r9", "h3_r8", "h3_r7", "neighborhood", "npu",
    "council_district", "zip",
    # relationships
    "parent_record_id", "related_record_ids", "is_revision", "is_master",
    # description (internal; the export trims and scrubs it)
    "description",
    # people (internal only: never exported or published)
    "owner_name", "applicant_name", "contractor_name", "contractor_license",
    # flags
    "is_public_owner", "suspect_value", "incomplete_capture", "flags",
]


def _read(name):
    p = os.path.join(PARSED, name + ".parquet")
    return pq.read_table(p).to_pylist() if os.path.exists(p) else []


def _group(rows, key="source_record_id"):
    g = defaultdict(list)
    for r in rows:
        g[r[key]].append(r)
    return g


def load_cpi(path=None) -> dict[int, float]:
    path = path or os.path.join(ROOT, "pipeline", "reference", "cpi_u_annual.csv")
    with open(path, encoding="utf-8") as f:
        return {int(r["year"]): float(r["cpi_u"]) for r in csv.DictReader(f)}


def to_dollars(v, year, cpi, base_year):
    if v is None or year is None or year not in cpi or base_year not in cpi:
        return None
    return round(v * cpi[base_year] / cpi[year], 2)


def quarter(d: date | None) -> str | None:
    return f"{d.year}Q{(d.month - 1) // 3 + 1}" if d else None


_ISSUED = re.compile(r"^issued$", re.I)
_NOT_PERMIT_ISSUE_TASK = re.compile(r"certificate|occupancy|\bco\b|license", re.I)
_FINAL_INSP = re.compile(r"final", re.I)
_PASS = re.compile(r"pass|approved|complete|in compliance|appr\b", re.I)


def workflow_dates(wf: list[dict]) -> dict:
    out = {"applied": None, "accepted": None, "issued": None, "finaled": None, "expired": None}
    dated = [w for w in wf if w.get("date")]
    if not dated:
        return out
    out["applied"] = min(w["date"] for w in dated)
    acc = [w["date"] for w in dated if (w.get("task") or "").lower().startswith("application intake")
           and (w.get("status") or "").lower() == "accepted"]
    out["accepted"] = min(acc) if acc else None
    iss = [w["date"] for w in dated if _ISSUED.match(w.get("status") or "")
           and not _NOT_PERMIT_ISSUE_TASK.search(w.get("task") or "")]
    out["issued"] = min(iss) if iss else None
    fin = [w["date"] for w in dated if (_NOT_PERMIT_ISSUE_TASK.search(w.get("task") or "")
                                        and _ISSUED.match(w.get("status") or ""))
           or re.match(r"^(final(ed)?|co issued)$", w.get("status") or "", re.I)]
    out["finaled"] = min(fin) if fin else None
    exp = [w["date"] for w in dated if (w.get("status") or "").lower() == "expired"]
    out["expired"] = min(exp) if exp else None
    return out


def pick_opendata(rows: list[dict]) -> dict | None:
    """One open-data row per record: the live layer over the 2009-2014 layer, then the
    latest status date (the historical layer repeats some records)."""
    if not rows:
        return None
    return sorted(rows, key=lambda r: (r["layer"] == "building_permits_live",
                                       r.get("status_date") or date.min))[-1]


def _first(*vals):
    for v in vals:
        if v not in (None, "", []):
            return v
    return None


def build(cfg, cw, log=print, census=True):
    mc = cfg["merge"]
    search = {r["source_record_id"]: r for r in _read("accela_search")}
    detail = {r["source_record_id"]: r for r in _read("accela_detail") if not r.get("parse_error")}
    od_all = _group(_read("opendata"))
    od = {k: pick_opendata(v) for k, v in od_all.items() if k}
    wf = _group(_read("workflow"))
    insp = _group(_read("inspections"))
    rel = _group(_read("relationships"))
    cpi = load_cpi()
    base_year = int(mc["dollars_year"])
    floor = float(mc["value_floor"])
    rev_rx = re.compile(mc["revision_desc"])
    report = defaultdict(Counter)
    decisions: list[str] = []
    conflicts: dict[str, list] = defaultdict(list)

    ids = set(search) | set(detail) | set(od)
    rows = {}
    for rid in sorted(ids):
        s, d, o = search.get(rid), detail.get(rid), od.get(rid)
        flags = []
        rtype = _first(d and d.get("record_type_raw"), s and s.get("record_type_raw"),
                       o and o.get("record_type_raw"))
        desc = _first(d and d.get("description"), s and s.get("description"),
                      o and o.get("description"))
        status = _first(d and d.get("status"), s and s.get("status"), o and o.get("status"))
        scope = " ".join(x for x in (d and d.get("scope_code"), d and d.get("occupancy_group"),
                                     o and o.get("use_raw")) if x)
        try:
            dims = cw.classify(rid, rtype, desc or "", scope)
        except KeyError as e:
            report["unmapped"][str(e)] += 1
            continue
        verdict = cw.status_verdict(status, s and s.get("search_date"))
        w = wf.get(rid, [])
        wd = workflow_dates(w)
        insps = insp.get(rid, [])
        done_insp = [i["date"] for i in insps if i.get("date") and "Completed" in (i.get("grid") or "")]
        fin_insp = [i["date"] for i in insps if i.get("date") and _FINAL_INSP.search(i.get("inspection_type") or "")
                    and _PASS.search(i.get("result") or "")]
        issued = wd["issued"] or (o and o.get("issued_from_status"))
        issued_src = "workflow" if wd["issued"] else ("opendata_status" if issued else None)
        search_date = s and s.get("search_date")
        applied = _first(wd["applied"], o and o.get("orig_opened"))
        if issued:
            event_date, event_src = issued, f"issued_{issued_src}"
        elif search_date:
            event_date, event_src = search_date, "search_date"
        elif o and o.get("opened"):
            event_date, event_src = o["opened"], "opened"
        else:
            event_date, event_src = None, None
        if event_src and not event_src.startswith("issued"):
            flags.append("event_date_not_issue_date")

        # ---- inclusion: issued permits only
        excluded = None
        if dims["kind"] not in SCORABLE_KINDS:
            excluded = "not_a_construction_permit"
        elif verdict == "duplicate":
            excluded = "duplicate"
        elif verdict == "not_issued" and not (issued and (status or "").strip().lower() not in
                                              ("void", "voided", "cancelled", "withdrawn")):
            excluded = "not_issued"
        elif verdict == "unmapped" and not issued:
            excluded = "status_unmapped"
            report["unmapped_status"][status] += 1
        if verdict == "ambiguous" and not excluded:
            flags.append("status_ambiguous")
        if verdict == "not_issued" and not excluded:
            flags.append("issued_then_status_changed")
        if event_date is None and not excluded:
            excluded = "no_date"

        # ---- values
        vd_raw = _first(d and d.get("valuation_declared"), o and o.get("valuation_declared"))
        vc_raw = d and d.get("valuation_calculated")
        vd = vd_raw if vd_raw is not None and vd_raw >= floor else None
        vc = vc_raw if vc_raw is not None and vc_raw >= floor else None
        if vd_raw is not None and vd is None:
            flags.append("declared_value_placeholder")
        if vc_raw is not None and vc is None and vc_raw != 0:
            flags.append("calculated_value_placeholder")
        if d and o and d.get("valuation_declared") and o.get("valuation_declared") and \
                abs(d["valuation_declared"] - o["valuation_declared"]) > 1:
            conflicts["valuation_declared (detail vs open data)"].append(
                (rid, d["valuation_declared"], o["valuation_declared"]))
        valuation = vc if vc is not None else vd
        vsrc = "calculated" if vc is not None else ("declared" if vd is not None else None)
        yr = event_date.year if event_date else None
        fees = d and d.get("fees_total")

        # ---- size
        du = d and d.get("dwelling_units")
        ua = d and d.get("units_added")
        ur = d and d.get("units_removed")
        if ua is None and du and dims["category"] == "NEW_CONSTRUCTION" and dims["occupancy_class"] == "residential":
            ua = du
        if ur is None and du and dims["category"] == "DEMOLITION" and dims["occupancy_class"] == "residential":
            ur = du

        # ---- location
        addr_raw = _first(s and s.get("address_raw"), o and o.get("address_raw"),
                          d and d.get("address_raw"))
        a = geocode.split_address(addr_raw)
        lat = o and o.get("lat")
        lon = o and o.get("lon")
        gq = None
        if lat is not None and lon is not None and ATL_BBOX[0] <= lat <= ATL_BBOX[1] and ATL_BBOX[2] <= lon <= ATL_BBOX[3]:
            gq = "source"
        else:
            lat = lon = None

        # ---- relationships
        rels = rel.get(rid, [])
        parents = [r for r in rels if r["relation"] == "parent"]
        parent = parents[0]["related_record_id"] if parents else None
        legacy_id = parent if parent and re.match(r"^BL[A-Z0-9]*-", parent) and dims["classified_by"] == "legacy_prefix" else None
        children = [r for r in rels if r["relation"] in ("child", "descendant")]

        # ---- people and flags
        people = {k: d and d.get(k) for k in ("owner_name", "applicant_name", "contractor_name",
                                               "contractor_license")}
        public = cw.is_public(people["owner_name"], people["applicant_name"], desc) or \
            dims["use_type"] == "airport"
        if d and d.get("capture_status") == "incomplete":
            flags.append("incomplete_capture")
        if o and s and o.get("record_type_raw") and s.get("record_type_raw") and \
                o["record_type_raw"] != s["record_type_raw"]:
            conflicts["record type (search vs open data)"].append((rid, s["record_type_raw"], o["record_type_raw"]))
        if o and s and o.get("status") and s.get("status") and o["status"] != s["status"]:
            report["status_differs_search_vs_opendata"][f"{o['status']} -> {s['status']}"] += 1

        rows[rid] = {
            "source": "accela" if (s or d) else "opendata", "source_record_id": rid,
            "legacy_record_id": legacy_id, "record_type_raw": rtype,
            "record_subtype_raw": o and o.get("record_subtype_raw"),
            "parser_version": PARSER_VERSION, "scraped_at": d and d.get("scraped_at"),
            "in_accela_search": bool(s), "has_detail": bool(d), "in_opendata": bool(o),
            "capture_status": d and d.get("capture_status"),
            "kind": dims["kind"], "category": dims["category"], "category_base": dims["category"],
            "work_class": dims["work_class"], "occupancy_class": dims["occupancy_class"],
            "use_type": dims["use_type"], "construction_type": d and d.get("construction_type"),
            "occupancy_group": d and d.get("occupancy_group"),
            "scope_tags": dims["scope_tags"], "classified_by": dims["classified_by"],
            "valuation_declared": vd, "valuation_declared_2026usd": to_dollars(vd, yr, cpi, base_year),
            "valuation_calculated": vc, "valuation_calculated_2026usd": to_dollars(vc, yr, cpi, base_year),
            "fees_total": fees, "fees_total_2026usd": to_dollars(fees, yr, cpi, base_year),
            "valuation": valuation, "valuation_2026usd": to_dollars(valuation, yr, cpi, base_year),
            "valuation_source": vsrc, "value_for_metrics_2026usd": None,
            "dwelling_units": du, "units_added": ua, "units_removed": ur,
            "sq_ft": d and d.get("sq_ft"), "stories": d and d.get("stories"),
            "buildings": d and d.get("buildings"),
            "applied": applied, "accepted": wd["accepted"], "issued": issued,
            "first_inspection": min(done_insp) if done_insp else None,
            "finaled": _first(wd["finaled"], min(fin_insp) if fin_insp else None),
            "expired": wd["expired"],
            "days_to_issue": (issued - applied).days if issued and applied else None,
            "days_to_final": None,
            "search_date": search_date, "event_date": event_date, "event_date_source": event_src,
            "status": status, "status_verdict": verdict,
            "status_history": json.dumps([[x.get("task"), x.get("status"),
                                           x["date"].isoformat() if x.get("date") else None] for x in w]) if w else None,
            "counted": excluded is None, "excluded_reason": excluded,
            "address_raw": addr_raw, "address_norm": a["address_norm"],
            "block_label": geocode.block_label(a["house_number"], a["street"]),
            "house_number": a["house_number"],
            "parcel_id": _first(d and d.get("parcel_id"), o and o.get("parcel_id")),
            "lat": lat, "lon": lon, "geocode_quality": gq, "in_city": None,
            "h3_r9": None, "h3_r8": None, "h3_r7": None, "neighborhood": None, "npu": None,
            "council_district": None, "zip": a["zip"],
            "parent_record_id": parent,
            "related_record_ids": sorted({r["related_record_id"] for r in rels}),
            "is_revision": bool(desc and rev_rx.search(desc)), "is_master": False,
            "description": desc, **people,
            "is_public_owner": bool(public), "suspect_value": False,
            "incomplete_capture": "incomplete_capture" in flags, "flags": flags,
            "_children": [c["related_record_id"] for c in children],
            "_street": a["street"], "_city": a["city"],
        }
        r = rows[rid]
        if r["finaled"] and r["issued"]:
            r["days_to_final"] = (r["finaled"] - r["issued"]).days

    # ---- second pass: relationships between records
    for rid, r in rows.items():
        p = rows.get(r["parent_record_id"]) if r["parent_record_id"] else None
        if p and p["kind"] == "building" and r["kind"] == "building" and p["category"] == r["category"] \
                and not r["is_revision"]:
            r["is_revision"] = True
            r["flags"].append("revision_by_parent_same_category")
        kids = [rows[c] for c in r["_children"] if c in rows and rows[c]["kind"] == "building"]
        r["is_master"] = bool(kids)

    # value for metrics: revisions add only the increase; masters give way to children
    for rid, r in rows.items():
        r["value_for_metrics_2026usd"] = r["valuation_2026usd"]
    for rid, r in rows.items():
        if r["is_revision"] and r["valuation_2026usd"] is not None:
            p = rows.get(r["parent_record_id"]) if r["parent_record_id"] else None
            if p and p["valuation_2026usd"] is not None:
                inc = max(0.0, r["valuation_2026usd"] - p["valuation_2026usd"])
                r["value_for_metrics_2026usd"] = round(inc, 2)
                r["flags"].append("revision_increase_only")
            else:
                r["value_for_metrics_2026usd"] = 0.0
                r["flags"].append("revision_parent_value_unknown")
            report["revisions"]["value adjusted"] += 1
    lo, hi = mc["master_children_ratio"]
    for rid, r in rows.items():
        if not r["is_master"] or r["valuation_2026usd"] is None:
            continue
        kids = [rows[c] for c in r["_children"] if c in rows and rows[c]["kind"] == "building"]
        kv = [k["valuation_2026usd"] for k in kids if k["valuation_2026usd"] is not None]
        if not kv:
            continue
        ratio = sum(kv) / r["valuation_2026usd"] if r["valuation_2026usd"] else 0
        if lo <= ratio <= hi:
            r["value_for_metrics_2026usd"] = 0.0
            r["flags"].append("master_children_counted")
            decisions.append(f"- {rid}: master value {r['valuation_2026usd']:,.0f}; {len(kv)} children sum "
                             f"{sum(kv):,.0f} (ratio {ratio:.2f}) -> children counted, master value set to 0")
        else:
            decisions.append(f"- {rid}: master value {r['valuation_2026usd']:,.0f}; {len(kv)} children sum "
                             f"{sum(kv):,.0f} (ratio {ratio:.2f}) -> outside {lo}-{hi}, both kept")

    # suspect values: absolute cap and multiple of the category-year median
    med_vals = defaultdict(list)
    for r in rows.values():
        if r["counted"] and r["valuation_2026usd"] is not None:
            med_vals[(r["category"], r["event_date"].year)].append(r["valuation_2026usd"])
    medians = {k: statistics.median(v) for k, v in med_vals.items() if len(v) >= 5}
    review = []
    for r in rows.values():
        v = r["valuation_2026usd"]
        if v is None or not r["event_date"]:
            continue
        m = medians.get((r["category"], r["event_date"].year))
        why = []
        if r["valuation"] is not None and r["valuation"] > mc["suspect_value_max"]:
            why.append(f"> ${mc['suspect_value_max']:,.0f}")
        if m and v > mc["suspect_value_median_multiple"] * m:
            why.append(f"> {mc['suspect_value_median_multiple']}x {r['category']} {r['event_date'].year} median (${m:,.0f})")
        if why:
            r["suspect_value"] = True
            r["flags"].append("suspect_value")
            if not mc["suspect_values_in_metrics"]:
                r["value_for_metrics_2026usd"] = None
            review.append((r, why, m))

    # category upgrade: an OTHER building permit with a high value is a major renovation
    for r in rows.values():
        if r["kind"] == "building" and r["category"] == "OTHER" and not r["suspect_value"] and \
                (r["valuation_2026usd"] or 0) >= cw.major_reno_value:
            r["category"] = "MAJOR_RENOVATION"
            r["flags"].append("category_upgraded_by_value")
            report["category_upgraded_by_value"][r["record_type_raw"]] += 1
    return rows, report, decisions, conflicts, review, medians


def locate(rows: dict, cfg, census: bool, log=print):
    """Coordinates (source, then Census via cache), areas and H3 cells."""
    cache = geocode.load_cache()
    todo = []
    for r in rows.values():
        if r["lat"] is None and r["counted"] and r["house_number"] and r["_street"]:
            key = r["address_norm"] or r["address_raw"]
            todo.append((key, f"{r['house_number']} {r['_street']}", r["_city"] or "Atlanta", r["zip"] or ""))
    if census and todo:
        n_new = len({t[0] for t in todo} - set(cache))
        log(f"geocoding: {n_new:,} uncached addresses -> Census batch geocoder")
        cache = geocode.geocode_missing(todo, cache, batch=int(cfg["geocode"]["census_batch_size"]), log=log)
    for r in rows.values():
        if r["lat"] is None:
            c = cache.get(r["address_norm"] or r["address_raw"] or "")
            if c and c["lat"] is not None:
                r["lat"], r["lon"], r["geocode_quality"] = c["lat"], c["lon"], c["quality"]
            elif c:
                r["geocode_quality"] = c["quality"]
            elif r["counted"]:
                r["geocode_quality"] = "not_geocoded" if r["house_number"] else "no_house_number"
    pts = {}
    for r in rows.values():
        if r["lat"] is not None:
            pts[f"{r['lat']:.6f},{r['lon']:.6f}"] = (r["lat"], r["lon"])
    areas = geocode.assign_areas([(k, la, lo) for k, (la, lo) in pts.items()])
    for r in rows.values():
        if r["lat"] is None:
            continue
        ar = areas[f"{r['lat']:.6f},{r['lon']:.6f}"]
        r["in_city"] = ar["in_city"]
        r["neighborhood"], r["npu"], r["council_district"] = ar["neighborhood"], ar["npu"], ar["council_district"]
        r["zip"] = r["zip"] if r["zip"] and r["zip"] != "00000" else ar["zip_area"]
        r.update(geocode.h3_cells(r["lat"], r["lon"]))
        if not ar["in_city"]:
            r["flags"].append("outside_city")


def write_outputs(rows: dict):
    out = [{c: r.get(c) for c in PERMIT_COLS} for r in rows.values()]
    tbl = pa.Table.from_pylist(out)
    tmp = os.path.join(ROOT, "data", "permits.parquet.part")
    pq.write_table(tbl, tmp, compression="zstd")
    os.replace(tmp, os.path.join(ROOT, "data", "permits.parquet"))
    dbp = os.path.join(ROOT, "data", "permits.duckdb")
    tmpdb = dbp + ".part"
    if os.path.exists(tmpdb):
        os.remove(tmpdb)
    con = duckdb.connect(tmpdb)
    pp = lambda n: os.path.join(PARSED, n + ".parquet").replace("\\", "/")
    con.execute(f"CREATE TABLE permits AS SELECT * FROM read_parquet('{os.path.join(ROOT, 'data', 'permits.parquet').replace(chr(92), '/')}')")
    con.execute(f"CREATE TABLE permit_attributes AS SELECT * FROM read_parquet('{pp('attributes')}')")
    for t in ("inspections", "fees", "workflow", "relationships"):
        con.execute(f"CREATE TABLE {t} AS SELECT * FROM read_parquet('{pp(t)}')")
    con.close()
    os.replace(tmpdb, dbp)
    return len(out)


def _pct(a, b):
    return f"{a / b:.1%}" if b else "n/a"


def write_reports(rows, report, decisions, conflicts, review, medians):
    os.makedirs(LOGS, exist_ok=True)
    allr = list(rows.values())
    counted = [r for r in allr if r["counted"]]
    L = ["# Merge report", "", f"Built {time.strftime('%Y-%m-%d %H:%M')} by `pipeline/merge.py` "
         f"(parser {PARSER_VERSION}).", "", "## Sources", "",
         "| | Records |", "|---|---|"]
    L.append(f"| All records | {len(allr):,} |")
    L.append(f"| In Accela search exports (tier 2) | {sum(r['in_accela_search'] for r in allr):,} |")
    L.append(f"| With an archived detail page | {sum(r['has_detail'] for r in allr):,} |")
    L.append(f"| In open data | {sum(r['in_opendata'] for r in allr):,} |")
    L.append(f"| Open data only (no Accela row yet) | {sum(r['in_opendata'] and not r['in_accela_search'] and not r['has_detail'] for r in allr):,} |")
    # match rate inside the period both cover
    both_start = min((r["search_date"] for r in allr if r["search_date"]), default=None)
    if both_start:
        od_in = [r for r in allr if r["in_opendata"] and r["event_date"] and r["event_date"] >= both_start]
        L += ["", f"**Match rate.** Of {len(od_in):,} open-data records dated on/after the earliest archived "
              f"search window ({both_start}), {_pct(sum(r['in_accela_search'] for r in od_in), len(od_in))} "
              "are in the Accela search exports. Unmatched ones are mostly records whose search window "
              "is not archived yet, or records the search 'Date' places in another week."]
    L += ["", "Accela takes precedence for every field it has (detail page, then search export); "
          "open data fills coordinates, declared value and the issue date where its status is still "
          "'Issued'.", "", "## Which records count", "", "| Reason | Records |", "|---|---|"]
    ex = Counter(r["excluded_reason"] or "counted" for r in allr)
    for k, v in ex.most_common():
        L.append(f"| {k} | {v:,} |")
    L += ["", "Counted records by kind and category:", "", "| Kind | Category | Records |", "|---|---|---|"]
    for (k, c), v in sorted(Counter((r["kind"], r["category"]) for r in counted).items()):
        L.append(f"| {k} | {c} | {v:,} |")
    L += ["", "## Event dates", "", "The spec's event date is the issue date. Where no issue date is "
          "archived yet, the record's search-export date (or the open-data opened date) stands in, and "
          "the record carries the flag `event_date_not_issue_date`.", "",
          "| Event date source | Counted records |", "|---|---|"]
    for k, v in Counter(r["event_date_source"] for r in counted).most_common():
        L.append(f"| {k} | {v:,} ({_pct(v, len(counted))}) |")
    L += ["", "## Status mapping", "", "| Status verdict | Records |", "|---|---|"]
    for k, v in Counter(r["status_verdict"] for r in allr).most_common():
        L.append(f"| {k} | {v:,} |")
    if report["unmapped_status"]:
        L += ["", "Statuses not in crosswalk.yaml (treated as not issued unless an issue date exists):", ""]
        for k, v in report["unmapped_status"].most_common(40):
            L.append(f"- `{k}`: {v:,}")
    L += ["", "## Values", ""]
    vals = [r for r in counted if r["valuation"] is not None]
    L.append(f"- Counted records with a usable valuation: {len(vals):,} ({_pct(len(vals), len(counted))}); "
             f"calculated {sum(r['valuation_source'] == 'calculated' for r in vals):,}, "
             f"declared {sum(r['valuation_source'] == 'declared' for r in vals):,}.")
    L.append(f"- Placeholder values below the floor treated as missing: "
             f"{sum('declared_value_placeholder' in r['flags'] for r in allr):,} declared.")
    L.append(f"- Suspect values (see `logs/value_review.md`): {len(review):,}.")
    L.append(f"- Revisions: {sum(r['is_revision'] for r in counted):,} counted records "
             f"({sum('revision_parent_value_unknown' in r['flags'] for r in counted):,} with no parent value, "
             "so they add $0).")
    L.append(f"- Category upgraded OTHER -> MAJOR_RENOVATION by value: "
             f"{sum('category_upgraded_by_value' in r['flags'] for r in counted):,}.")
    L += ["", "## Master / phased permits", ""] + (decisions or ["- none found in the archived pages yet"])
    L += ["", "## Location", "", "| Geocode quality (counted records) | Records |", "|---|---|"]
    for k, v in Counter(r["geocode_quality"] for r in counted).most_common():
        L.append(f"| {k} | {v:,} |")
    out_city = [r for r in counted if r["in_city"] is False]
    L.append("")
    L.append(f"Outside the City of Atlanta boundary (kept in `permits`, dropped from the map): {len(out_city):,}.")
    for r in out_city[:15]:
        L.append(f"- {r['source_record_id']} {r['record_type_raw']} — {r['block_label'] or ''}, zip {r['zip']}")
    L += ["", "## Conflicts", ""]
    for k, lst in conflicts.items():
        L.append(f"- {k}: {len(lst):,}" + ("; e.g. " + ", ".join(f"{a} ({b} vs {c})" for a, b, c in lst[:5]) if lst else ""))
    if not conflicts:
        L.append("- none")
    if report["status_differs_search_vs_opendata"]:
        L += ["", "Status differs between open data (snapshot) and the newer search export "
              "(search export wins):", ""]
        for k, v in report["status_differs_search_vs_opendata"].most_common(15):
            L.append(f"- {k}: {v:,}")
    with open(os.path.join(LOGS, "merge_report.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")

    V = ["# Value review", "", "Valuations flagged `suspect_value`: above the absolute cap, or more than "
         "the configured multiple of the median for the same category and year. They stay in `permits` "
         "and are left out of value metrics until reviewed (`merge.suspect_values_in_metrics`). "
         "Location is block-level.", "",
         "| Record | Type | Event date | Valuation | 2026 $ | Source | Block | Why |", "|---|---|---|---|---|---|---|---|"]
    for r, why, m in sorted(review, key=lambda x: -(x[0]["valuation_2026usd"] or 0)):
        V.append(f"| {r['source_record_id']} | {r['record_type_raw']} | {r['event_date']} | "
                 f"{r['valuation']:,.0f} | {r['valuation_2026usd']:,.0f} | {r['valuation_source']} | "
                 f"{r['block_label'] or ''} | {'; '.join(why)} |")
    with open(os.path.join(LOGS, "value_review.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(V) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--no-census", action="store_true", help="use only cached geocodes")
    a = ap.parse_args(argv)
    cfg = load_config()
    cw = classify.load()
    t0 = time.time()
    rows, report, decisions, conflicts, review, medians = build(cfg, cw)
    if report["unmapped"]:
        print("UNMAPPED RECORD TYPES (add them to pipeline/crosswalk.yaml):", file=sys.stderr)
        for t, n in report["unmapped"].most_common():
            print(f"  {n:7d}  {t}", file=sys.stderr)
        return 2
    print(f"merged {len(rows):,} records ({time.time() - t0:.0f}s)")
    locate(rows, cfg, census=cfg["geocode"]["census"] and not a.no_census)
    n = write_outputs(rows)
    write_reports(rows, report, decisions, conflicts, review, medians)
    print(f"wrote data/permits.parquet ({n:,} rows), data/permits.duckdb, logs/merge_report.md, "
          f"logs/value_review.md ({time.time() - t0:.0f}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
