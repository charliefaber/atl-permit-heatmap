"""Phase 3: static export for the web app.

Reads data/scores/*.parquet, data/scores/quarters.json and data/permits.parquet and writes
web/public/data/:
  manifest.json                       quarters + flags, metrics, views, credits, data-through
  hex/r{9,8,7}/{quarter}.json         all permits, columnar arrays (from Phase 2 scores)
  views/{view}/r{9,8,7}/{quarter}.json one set per preset in pipeline/views.yaml
  views/{view}/series_r{res}.json     per-hex series for the detail sparkline under a view
  detail/{parent}.json                hex detail: series, baselines, top projects per year;
                                      r8/r7 hexes grouped by their r6 parent, r9 by their r7 parent
  hex_m/r{res}/{YYYY-MM}.json         monthly counts / value / weighted per hex (the map's time steps)
  views/{view}/m/r{res}/{YYYY-MM}.json monthly view values
  intro_r8.json                       every month's r8 counts in one file (load-time animation)
  manifest.json "bins"                color-bin breaks pooled over every fully covered quarter/month
  areas/neighborhoods.json, npu.json  simplified boundaries + per-area series
  areas/city.json                     city limits outline
  areas/transit.json                  BeltLine, MARTA rail + stations, streetcar (map overlay)
  area_detail/{level}/{slug}.json     top projects per year for one neighborhood / NPU
  permits_public.parquet              public-safe rows for the custom-view builder
and logs/export_report.md with real file sizes (raw and gzip).

Privacy (SPEC Phase 3): aggregates only on the map; project lists carry category, scrubbed
description, value, date and block label (full address only for commercial/public work);
the parquet has no record ids, addresses, parcels, coordinates or names.

Output is deterministic: sorted keys, sorted rows, rounded numbers, and the build time is the
Phase 2 build time, so re-running an unchanged build gives byte-identical files.

Run: .venv\\Scripts\\python.exe -m pipeline.export
"""
from __future__ import annotations

import gzip
from datetime import date, timedelta
import json
import math
import os
import re
import shutil
import statistics
import sys
import time
from collections import Counter, defaultdict

import duckdb
import h3
import pyarrow as pa
import pyarrow.parquet as pq
import yaml

from .config import ROOT, load_config
from .privacy import public_location, scrub_description
from .score import CATS, qkey, record_points, series_metrics, teardowns

SCORES = os.path.join(ROOT, "data", "scores")
OUT = os.path.join(ROOT, "web", "public", "data")
REF = os.path.join(ROOT, "pipeline", "reference")
VIEWS = os.path.join(ROOT, "pipeline", "views.yaml")
LABELS = {"ratio": 0, "new_activity": 1, "no_activity": 2, "insufficient_history": 3}
VALUE_FIELDS = {"default": "value_for_metrics_2026usd",
                "valuation_declared": "valuation_declared_2026usd",
                "valuation_calculated": "valuation_calculated_2026usd",
                "fees_total": "fees_total_2026usd"}
METRICS = ["count", "value_sum", "value_median", "units_added", "teardown", "weighted"]
TOP_PER_YEAR = 10
RESOLUTIONS = (9, 8, 7)
N_BINS = 7


def detail_parent(h: str) -> str:
    """Detail files hold r8/r7 hexes by r6 parent and r9 hexes by r7 parent (smaller files)."""
    return h3.cell_to_parent(h, 7 if h3.get_resolution(h) == 9 else 6)


def pooled_bins(values) -> list[float]:
    """N_BINS-1 quantile breaks over the positive values. Pooled over all quarters so colors
    mean the same thing in every quarter and each color covers a similar share of cells."""
    pos = sorted(v for v in values if v is not None and v > 0)
    if not pos:
        return []
    out = []
    for k in range(1, N_BINS):
        x = (len(pos) - 1) * k / N_BINS
        lo = int(math.floor(x))
        hi = min(lo + 1, len(pos) - 1)
        out.append(round(pos[lo] + (pos[hi] - pos[lo]) * (x - lo), 3))
    return out

PERMIT_COLS = [
    "source_record_id", "counted", "in_city", "event_date", "event_date_source", "category", "kind",
    "work_class", "occupancy_class", "use_type", "construction_type", "scope_tags",
    "valuation_declared_2026usd", "valuation_calculated_2026usd", "fees_total_2026usd",
    "value_for_metrics_2026usd", "units_added", "dwelling_units", "sq_ft", "is_public_owner",
    "is_revision", "suspect_value", "h3_r9", "h3_r8", "h3_r7", "block_label", "address_norm",
    "parcel_id", "neighborhood", "npu", "council_district", "zip", "description",
    "owner_name", "applicant_name", "contractor_name"]
PRIVATE = ("owner_name", "applicant_name", "contractor_name")


# ---------------------------------------------------------------- helpers

def rnd(x, nd=0):
    """Round for output; None and non-finite values become None."""
    if x is None or (isinstance(x, float) and not math.isfinite(x)):
        return None
    if nd == 0:
        return int(round(x))
    return round(float(x), nd)


def dump(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, separators=(",", ":"), sort_keys=True, ensure_ascii=False, allow_nan=False)


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")


def match(r: dict, filt: dict | None) -> bool:
    """The views.yaml filter grammar."""
    for field, cond in (filt or {}).items():
        val = r.get(field)
        vals = list(val) if isinstance(val, (list, tuple)) else [val]
        if isinstance(cond, dict):
            if "not" in cond:
                bad = set(cond["not"] if isinstance(cond["not"], list) else [cond["not"]])
                if any(v in bad for v in vals):
                    return False
            if "min" in cond or "max" in cond:
                if val is None:
                    return False
                if "min" in cond and val < cond["min"]:
                    return False
                if "max" in cond and val > cond["max"]:
                    return False
        elif isinstance(cond, list):
            if not any(v in cond for v in vals):
                return False
        elif cond not in vals:
            return False
    return True


def load_views(path=VIEWS) -> dict:
    with open(path, encoding="utf-8") as f:
        views = yaml.safe_load(f) or {}
    for vid, v in views.items():
        if not re.fullmatch(r"[a-z0-9_]+", vid):
            raise ValueError(f"view id {vid!r}: use lowercase letters, digits and _")
        if v.get("metric") not in METRICS:
            raise ValueError(f"view {vid}: metric must be one of {METRICS}")
        if v.get("value_field", "default") not in VALUE_FIELDS:
            raise ValueError(f"view {vid}: value_field must be one of {list(VALUE_FIELDS)}")
    return views


def metric_series(recs, metric, value_col, qs, sc, vf_cap, vf_missing, td_ids, key="quarter"):
    """Per-period value of one metric for one group of records (periods = quarters, or months
    with key="month")."""
    qi = {q: i for i, q in enumerate(qs)}
    if metric == "value_median":
        buckets = [[] for _ in qs]
        for r in recs:
            v = r[value_col]
            if v is not None and v > 0:
                buckets[qi[r[key]]].append(v)
        return [statistics.median(b) if b else None for b in buckets]
    out = [0.0] * len(qs)
    for r in recs:
        i = qi[r[key]]
        if metric == "count":
            out[i] += 1
        elif metric == "value_sum":
            v = r[value_col]
            out[i] += v if v is not None and v > 0 else 0
        elif metric == "units_added":
            out[i] += r["units_added"] or 0
        elif metric == "teardown":
            out[i] += 1 if r["source_record_id"] in td_ids else 0
        elif metric == "weighted":
            out[i] += record_points(r, sc, vf_cap, None, True, vf_missing)
    return out


def project_entry(r, names_of) -> list:
    """[date, category, value, description, location] — public-safe."""
    residential = r["occupancy_class"] not in ("commercial", "institutional", "industrial") \
        and not r["is_public_owner"]
    desc = scrub_description(r["description"], names_of(r), residential=residential)
    v = r["value_for_metrics_2026usd"]
    return [r["event_date"].isoformat(), r["category"], rnd(v) if v and v > 0 else None,
            desc, public_location(r)]


def top_projects(recs, names_of, n=TOP_PER_YEAR):
    """Top projects by value per year: {year: [entries]}."""
    by_year = defaultdict(list)
    for r in recs:
        v = r["value_for_metrics_2026usd"]
        if v and v > 0 and not r["suspect_value"]:
            by_year[r["event_date"].year].append(r)
    out = {}
    for y in sorted(by_year):
        rs = sorted(by_year[y], key=lambda r: (-r["value_for_metrics_2026usd"], r["source_record_id"]))
        out[str(y)] = [project_entry(r, names_of) for r in rs[:n]]
    return out


def baseline_line(series, qs, sc, base_cfg, skip):
    return [rnd(m[1], 2) if m[1] is not None else None
            for m in series_metrics([x or 0 for x in series], qs, sc, base_cfg, skip=skip)]


# ---------------------------------------------------------------- sections

def write_main_hex(out, res, table, qs):
    """hex/r{res}/{quarter}.json from the Phase 2 score table."""
    by_q = defaultdict(list)
    for r in table:
        by_q[r["quarter"]].append(r)
    sizes = {}
    for q in qs:
        rows = sorted(by_q.get(q, []), key=lambda r: r["area"])
        rows = [r for r in rows if r["count"] or (r["trailing_weighted"] or 0) > 0]
        doc = {"quarter": q, "res": res, "h3": [r["area"] for r in rows],
               "count": [r["count"] for r in rows],
               "weighted": [rnd(r["weighted"], 2) for r in rows],
               "change": [rnd(r["change_adj"], 3) for r in rows],
               "change_label": [LABELS.get(r["change_label"], 3) for r in rows],
               "value_change": [rnd(r["value_change"], 3) for r in rows],
               "value_change_label": [LABELS.get(r["value_change_label"], 3) for r in rows],
               "teardown": [r["teardown"] for r in rows],
               "value_sum": [rnd(r["value_sum"]) for r in rows],
               "value_median": [rnd(r["value_median"]) for r in rows],
               "value_coverage": [rnd(r["value_coverage"], 3) for r in rows],
               "by_category": {c: {"count": [r[f"count_{c}"] for r in rows],
                                   "value_sum": [rnd(r[f"value_sum_{c}"]) for r in rows]} for c in CATS}}
        dump(os.path.join(out, "hex", f"r{res}", f"{q}.json"), doc)
        sizes[q] = len(rows)
    return sizes


def write_view(out, vid, view, recs, qs, sc, vf_cap, vf_missing, td_ids, base_cfg, skip, bins_out=None,
               months=None):
    """Quarterly files (value + change) and, with `months`, monthly files (value only; the
    map takes change from the month's quarter)."""
    month_i = {m: i for i, m in enumerate(months or [])}
    month_q = {m: qs.index(month_quarter(m)) for m in (months or [])}
    metric = view["metric"]
    vcol = VALUE_FIELDS[view.get("value_field", "default")]
    sel = [r for r in recs if match(r, view.get("filter"))]
    for res in RESOLUTIONS:
        groups = defaultdict(list)
        for r in sel:
            groups[r[f"h3_r{res}"]].append(r)
        series, change, label, cover = {}, {}, {}, {}
        for h, rs in groups.items():
            s = metric_series(rs, metric, vcol, qs, sc, vf_cap, vf_missing, td_ids)
            series[h] = s
            cnt = metric_series(rs, "count", vcol, qs, sc, vf_cap, vf_missing, td_ids)
            withv = [0] * len(qs)
            for r in rs:
                v = r[vcol]
                if v is not None and v > 0:
                    withv[qs.index(r["quarter"])] += 1
            cover[h] = [(withv[i] / cnt[i]) if cnt[i] else None for i in range(len(qs))]
            if metric == "value_median":
                change[h] = [None] * len(qs)
                label[h] = [3] * len(qs)
            else:
                m = series_metrics(s, qs, sc, base_cfg, skip=skip)
                change[h] = [x[2] for x in m]
                label[h] = [LABELS[x[4]] for x in m]
        for i, q in enumerate(qs):
            hs = sorted(h for h in series if (series[h][i] or 0) > 0 or change[h][i] is not None
                        or label[h][i] == 1)
            nd = 0 if metric in ("count", "units_added", "teardown", "value_sum", "value_median") else 2
            doc = {"quarter": q, "res": res, "view": vid, "metric": metric, "h3": hs,
                   "value": [rnd(series[h][i], nd) for h in hs],
                   "change": [rnd(change[h][i], 3) for h in hs],
                   "change_label": [label[h][i] for h in hs],
                   "value_coverage": [rnd(cover[h][i], 3) for h in hs]}
            dump(os.path.join(out, "views", vid, f"r{res}", f"{q}.json"), doc)
        if months:
            mvals = []
            full_m = [i for i, m in enumerate(months) if not (skip and month_q[m] in skip)]
            mseries = {}
            for h, rs in groups.items():
                ms = metric_series(rs, metric, vcol, months, sc, vf_cap, vf_missing, td_ids, key="month")
                mc = metric_series(rs, "count", vcol, months, sc, vf_cap, vf_missing, td_ids, key="month")
                mv = [0] * len(months)
                for r in rs:
                    v = r[vcol]
                    if v is not None and v > 0:
                        mv[month_i[r["month"]]] += 1
                mseries[h] = (ms, [(mv[i] / mc[i]) if mc[i] else None for i in range(len(months))])
                mvals.extend(ms[i] for i in full_m)
            nd = 0 if metric in ("count", "units_added", "teardown", "value_sum", "value_median") else 2
            for i, m in enumerate(months):
                hs = sorted(h for h in mseries if (mseries[h][0][i] or 0) > 0)
                dump(os.path.join(out, "views", vid, "m", f"r{res}", f"{m}.json"),
                     {"month": m, "res": res, "view": vid, "metric": metric, "h3": hs,
                      "value": [rnd(mseries[h][0][i], nd) for h in hs],
                      "value_coverage": [rnd(mseries[h][1][i], 3) for h in hs]})
            if bins_out is not None:
                bins_out[f"m_r{res}"] = pooled_bins(mvals)
        if bins_out is not None:
            bins_out[f"r{res}"] = pooled_bins(x for h in series for i, x in enumerate(series[h])
                                              if not skip or i not in skip)
        dump(os.path.join(out, "views", vid, f"series_r{res}.json"),
             {"metric": metric, "quarters": qs,
              "series": {h: [rnd(x, 2) for x in series[h]] for h in sorted(series)},
              "baseline": {h: baseline_line(series[h], qs, sc, base_cfg, skip) for h in sorted(series)}
              if metric != "value_median" else {}})
    return len(sel)


def month_quarter(m: str) -> str:
    y, mo = m.split("-")
    return f"{y}Q{(int(mo) - 1) // 3 + 1}"


def months_of(qs) -> list[str]:
    out = []
    for q in qs:
        y, n = q.split("Q")
        out.extend(f"{y}-{(int(n) - 1) * 3 + k:02d}" for k in (1, 2, 3))
    return out


def last_full_month(data_through: str) -> str:
    """The latest month the data fully covers: the month of data_through if that is its last
    day, else the month before."""
    d = date.fromisoformat(data_through)
    if (d + timedelta(days=1)).month != d.month:
        return f"{d.year}-{d.month:02d}"
    p = d.replace(day=1) - timedelta(days=1)
    return f"{p.year}-{p.month:02d}"


def write_monthly(out, recs, months, sc, vf_cap, vf_missing, skip_months):
    """hex_m/r{res}/{YYYY-MM}.json (count, weighted, value_sum, value_coverage, by_category) and
    intro_r8.json (counts for every month in one file, for the load-time animation).
    Returns pooled monthly bins per resolution."""
    mi = {m: i for i, m in enumerate(months)}
    bins = {}
    for res in RESOLUTIONS:
        cell = defaultdict(lambda: defaultdict(lambda: {"count": 0, "weighted": 0.0, "value_sum": 0.0, "nv": 0,
                                                         "by_cat": Counter(), "val_cat": Counter()}))
        for r in recs:
            c = cell[r["month"]][r[f"h3_r{res}"]]
            c["count"] += 1
            c["weighted"] += record_points(r, sc, vf_cap, None, True, vf_missing)
            c["by_cat"][r["category"]] += 1
            v = r["value_for_metrics_2026usd"]
            if v is not None and v > 0:
                c["value_sum"] += v
                c["nv"] += 1
                c["val_cat"][r["category"]] += v
        pooled = {"count": [], "weighted": [], "value_sum": []}
        intro_h3 = sorted({h for m in cell for h in cell[m]}) if res == 8 else []
        hidx = {h: i for i, h in enumerate(intro_h3)}
        intro = []
        for m in months:
            hs = sorted(cell[m]) if m in cell else []
            rows = [cell[m][h] for h in hs]
            if mi[m] not in skip_months:
                for k in pooled:
                    pooled[k].extend(r[k] for r in rows)
            dump(os.path.join(out, "hex_m", f"r{res}", f"{m}.json"), {
                "month": m, "res": res, "h3": hs,
                "count": [r["count"] for r in rows],
                "weighted": [rnd(r["weighted"], 2) for r in rows],
                "value_sum": [rnd(r["value_sum"]) for r in rows],
                "value_coverage": [rnd(r["nv"] / r["count"], 3) for r in rows],
                "by_category": {c: {"count": [r["by_cat"][c] for r in rows],
                                    "value_sum": [rnd(r["val_cat"][c]) for r in rows]} for c in CATS}})
            if res == 8:
                intro.append([[hidx[h] for h in hs], [r["count"] for r in rows]])
        if res == 8:
            dump(os.path.join(out, "intro_r8.json"), {"months": months, "h3": intro_h3, "data": intro})
        bins[f"r{res}"] = {k: pooled_bins(v) for k, v in pooled.items()}
    return bins


def write_details(out, recs, tables, qs, sc, base_cfg, skip, names_of):
    """detail/{parent}.json: see detail_parent()."""
    qi = {q: i for i, q in enumerate(qs)}
    recs_by = {res: defaultdict(list) for res in RESOLUTIONS}
    for r in recs:
        for res in RESOLUTIONS:
            recs_by[res][r[f"h3_r{res}"]].append(r)
    files = defaultdict(dict)
    for res in RESOLUTIONS:
        rows_by = defaultdict(list)
        for row in tables[res]:
            rows_by[row["area"]].append(row)
        for h, rows in rows_by.items():
            ser = {k: [0] * len(qs) for k in ("count", "weighted", "value_sum", "teardown")}
            for k in ("change", "value_change", "value_coverage"):
                ser[k] = [None] * len(qs)
            for row in rows:
                i = qi[row["quarter"]]
                ser["count"][i] = row["count"]
                ser["weighted"][i] = rnd(row["weighted"], 2)
                ser["value_sum"][i] = rnd(row["value_sum"])
                ser["teardown"][i] = row["teardown"]
                ser["change"][i] = rnd(row["change_adj"], 3)
                ser["value_change"][i] = rnd(row["value_change"], 3)
                ser["value_coverage"][i] = rnd(row["value_coverage"], 3)
            doc = {"series": ser,
                   "baseline": {k: baseline_line(ser[k], qs, sc, base_cfg, skip)
                                for k in ("count", "weighted", "value_sum")},
                   "projects": top_projects(recs_by[res].get(h, []), names_of, 5 if res == 9 else TOP_PER_YEAR)}
            files[detail_parent(h)].setdefault(f"r{res}", {})[h] = doc
    for p, doc in files.items():
        dump(os.path.join(out, "detail", f"{p}.json"), doc)
    return len(files)


def write_areas(out, con, level, table, recs, qs, names_of):
    """areas/{level}.json (GeoJSON + series) and area_detail/{level}/{slug}.json."""
    fname = {"neighborhood": "neighborhoods", "npu": "npu"}[level]
    src = os.path.join(REF, f"{fname}.geojson").replace("\\", "/")
    geoms = con.execute(f"""
        SELECT NAME, NPU, ACRES, ST_AsGeoJSON(ST_SimplifyPreserveTopology(geom, 0.00015))
        FROM ST_Read('{src}') ORDER BY NAME""").fetchall()
    qi = {q: i for i, q in enumerate(qs)}
    ser = defaultdict(lambda: {k: [0] * len(qs) for k in ("count", "weighted", "value_sum")}
                      | {"change": [None] * len(qs), "value_per_acre": [None] * len(qs)})
    for row in table:
        s = ser[row["area"]]
        i = qi[row["quarter"]]
        s["count"][i] = row["count"]
        s["weighted"][i] = rnd(row["weighted"], 2)
        s["value_sum"][i] = rnd(row["value_sum"])
        s["change"][i] = rnd(row["change_adj"], 3)
        s["value_per_acre"][i] = rnd(row.get("value_per_acre"))
    feats = []
    for name, npu, acres, gj in geoms:
        geom = json.loads(gj)
        feats.append({"type": "Feature", "geometry": _round_coords(geom),
                      "properties": {"name": name, "slug": slug(name), "npu": npu,
                                     "acres": rnd(acres, 1), "series": ser.get(name)}})
    dump(os.path.join(out, "areas", f"{fname}.json"),
         {"type": "FeatureCollection", "level": level, "quarters": qs, "features": feats})
    by_area = defaultdict(list)
    for r in recs:
        if r[level]:
            by_area[r[level]].append(r)
    for name, rs in by_area.items():
        dump(os.path.join(out, "area_detail", level, f"{slug(name)}.json"),
             {"name": name, "projects": top_projects(rs, names_of)})
    return len(feats)


def _round_coords(g, nd=5):
    def r(c):
        if isinstance(c[0], (int, float)):
            return [round(c[0], nd), round(c[1], nd)]
        return [r(x) for x in c]
    return {"type": g["type"], "coordinates": r(g["coordinates"])}


def write_transit(out, con):
    """areas/transit.json: MARTA rail (one line per route, simplified), stations, streetcar and
    BeltLine trails, for the map overlay. Source: pipeline/reference (City of Atlanta DPCD)."""
    def src(name):
        return os.path.join(REF, f"{name}.geojson").replace("\\", "/")
    feats = []
    rows = con.execute(f"""
        SELECT SHORTNAME, any_value(LONGNAME), ST_AsGeoJSON(ST_Simplify(ST_LineMerge(ST_Union_Agg(geom)), 0.00003))
        FROM ST_Read('{src("marta_rail_lines")}') GROUP BY SHORTNAME ORDER BY SHORTNAME""").fetchall()
    for short, long_, gj in rows:
        name = (long_ or short).split("-", 1)[-1].strip()
        feats.append({"type": "Feature", "geometry": _round_coords(json.loads(gj)),
                      "properties": {"kind": "rail", "line": short.title(), "name": f"MARTA {short.title()} Line ({name})"}})
    rows = con.execute(f"""SELECT NAME, STATUS, ST_AsGeoJSON(ST_Simplify(geom, 0.00003))
                           FROM ST_Read('{src("streetcar")}')""").fetchall()
    for name, status, gj in rows:
        feats.append({"type": "Feature", "geometry": _round_coords(json.loads(gj)),
                      "properties": {"kind": "streetcar", "name": name or "Atlanta Streetcar", "status": status}})
    rows = con.execute(f"""SELECT NAME, STATUS, TYPE, MILES, ST_AsGeoJSON(ST_Simplify(geom, 0.00003))
                           FROM ST_Read('{src("beltline_trails")}') ORDER BY NAME, STATUS""").fetchall()
    for name, status, typ, miles, gj in rows:
        feats.append({"type": "Feature", "geometry": _round_coords(json.loads(gj)),
                      "properties": {"kind": "beltline", "name": name, "status": status,
                                     "built": status == "Completed", "main": typ == "Main",
                                     "miles": rnd(miles, 1)}})
    rows = con.execute(f"""SELECT STATION, ST_X(geom), ST_Y(geom) FROM ST_Read('{src("marta_rail_stations")}')
                           ORDER BY STATION""").fetchall()
    for name, x, y in rows:
        feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [round(x, 5), round(y, 5)]},
                      "properties": {"kind": "station", "name": (name or "").title().replace("Marta", "MARTA")}})
    dump(os.path.join(out, "areas", "transit.json"), {"type": "FeatureCollection", "features": feats})
    return len(feats)


def write_city(out, con):
    src = os.path.join(REF, "city_limits.geojson").replace("\\", "/")
    gj = con.execute(f"""SELECT ST_AsGeoJSON(ST_SimplifyPreserveTopology(ST_Union_Agg(geom), 0.0002))
                         FROM ST_Read('{src}')""").fetchone()[0]
    dump(os.path.join(out, "areas", "city.json"),
         {"type": "Feature", "properties": {"name": "City of Atlanta"},
          "geometry": _round_coords(json.loads(gj))})


PUBLIC_SCHEMA = pa.schema([
    ("quarter", pa.string()), ("year", pa.int16()), ("event_date", pa.date32()),
    ("event_date_source", pa.string()), ("category", pa.string()), ("kind", pa.string()),
    ("work_class", pa.string()), ("occupancy_class", pa.string()), ("use_type", pa.string()),
    ("construction_type", pa.string()), ("scope_tags", pa.list_(pa.string())),
    ("value_2026usd", pa.float64()), ("valuation_declared_2026usd", pa.float64()),
    ("valuation_calculated_2026usd", pa.float64()), ("fees_total_2026usd", pa.float64()),
    ("units_added", pa.float64()), ("dwelling_units", pa.float64()), ("sq_ft", pa.float64()),
    ("is_public_owner", pa.bool_()), ("is_revision", pa.bool_()), ("suspect_value", pa.bool_()),
    ("teardown_rebuild", pa.bool_()), ("weighted_points", pa.float32()),
    ("h3_r9", pa.string()), ("h3_r8", pa.string()), ("h3_r7", pa.string()),
    ("block_label", pa.string()), ("neighborhood", pa.string()), ("npu", pa.string()),
    ("council_district", pa.string()), ("zip", pa.string()), ("description", pa.string())])


def write_public_parquet(path, recs, qs, sc, vf_cap, vf_missing, td_ids, names_of):
    """One row group per quarter, rows sorted within it, so DuckDB-WASM can range-read."""
    order = {q: i for i, q in enumerate(qs)}
    rows = sorted(recs, key=lambda r: (order[r["quarter"]], r["event_date"], r["h3_r9"] or "",
                                       r["source_record_id"]))
    tmp = path + ".part"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    writer = pq.ParquetWriter(tmp, PUBLIC_SCHEMA, compression="zstd", compression_level=9,
                              write_statistics=True)
    try:
        i = 0
        while i < len(rows):
            q = rows[i]["quarter"]
            j = i
            while j < len(rows) and rows[j]["quarter"] == q:
                j += 1
            batch = []
            for r in rows[i:j]:
                residential = r["occupancy_class"] not in ("commercial", "institutional", "industrial") \
                    and not r["is_public_owner"]
                batch.append({
                    "quarter": q, "year": r["event_date"].year, "event_date": r["event_date"],
                    "event_date_source": r["event_date_source"], "category": r["category"],
                    "kind": r["kind"], "work_class": r["work_class"],
                    "occupancy_class": r["occupancy_class"], "use_type": r["use_type"],
                    "construction_type": r["construction_type"], "scope_tags": r["scope_tags"] or [],
                    "value_2026usd": _pos(r["value_for_metrics_2026usd"]),
                    "valuation_declared_2026usd": _pos(r["valuation_declared_2026usd"]),
                    "valuation_calculated_2026usd": _pos(r["valuation_calculated_2026usd"]),
                    "fees_total_2026usd": _pos(r["fees_total_2026usd"]),
                    "units_added": r["units_added"], "dwelling_units": r["dwelling_units"],
                    "sq_ft": r["sq_ft"], "is_public_owner": bool(r["is_public_owner"]),
                    "is_revision": bool(r["is_revision"]), "suspect_value": bool(r["suspect_value"]),
                    "teardown_rebuild": r["source_record_id"] in td_ids,
                    "weighted_points": round(record_points(r, sc, vf_cap, None, True, vf_missing), 3),
                    "h3_r9": r["h3_r9"], "h3_r8": r["h3_r8"], "h3_r7": r["h3_r7"],
                    "block_label": r["block_label"], "neighborhood": r["neighborhood"],
                    "npu": r["npu"], "council_district": r["council_district"], "zip": r["zip"],
                    "description": scrub_description(r["description"], names_of(r),
                                                     residential=residential)})
            writer.write_table(pa.Table.from_pylist(batch, schema=PUBLIC_SCHEMA),
                               row_group_size=len(batch) + 1)
            i = j
    finally:
        writer.close()
    os.replace(tmp, path)
    assert not set(PRIVATE) & set(PUBLIC_SCHEMA.names)


def _pos(v):
    return round(v, 2) if v is not None and v > 0 else None


def swap_dir(stage, out):
    """Replace `out` with `stage`. On Windows a watcher (e.g. the Vite dev server) can hold the
    folder open, so retry the rename, then fall back to copying the files over."""
    shutil.rmtree(out, ignore_errors=True)
    for _ in range(5):
        try:
            os.replace(stage, out)
            return
        except PermissionError:
            time.sleep(0.5)
    shutil.rmtree(out, ignore_errors=True)
    shutil.copytree(stage, out, dirs_exist_ok=True)
    shutil.rmtree(stage, ignore_errors=True)


def hex_names(recs):
    """Most common neighborhood per hex, for labels and the table view."""
    out = {}
    for res in RESOLUTIONS:
        c = defaultdict(Counter)
        for r in recs:
            if r["neighborhood"]:
                c[r[f"h3_r{res}"]][r["neighborhood"]] += 1
        out[f"r{res}"] = {h: sorted(cnt.items(), key=lambda kv: (-kv[1], kv[0]))[0][0] for h, cnt in sorted(c.items())}
    return out


# ---------------------------------------------------------------- size report

def size_report(out, qs, as_of):
    def gz(p):
        with open(p, "rb") as f:
            return len(gzip.compress(f.read(), 9))
    groups = defaultdict(lambda: [0, 0, 0])
    for dp, _, fs in os.walk(out):
        for fn in fs:
            p = os.path.join(dp, fn)
            rel = os.path.relpath(p, out).replace("\\", "/")
            key = rel.split("/")[0]
            if key in ("hex", "views"):
                key = "/".join(rel.split("/")[:2]) if key == "hex" else "views/*"
            g = groups[key]
            g[0] += 1
            g[1] += os.path.getsize(p)
            g[2] += gz(p) if not fn.endswith(".parquet") else os.path.getsize(p)
    initial = [os.path.join(out, "manifest.json"), os.path.join(out, "hex", "r8", f"{as_of}.json")]
    init_gz = sum(gz(p) for p in initial if os.path.exists(p))
    lines = ["# Export report", "", f"Default quarter: {as_of}. Sizes are of the data files only; the",
             "JS bundle is reported by `npm run build`.", "",
             f"Initial data load (manifest + r8 for {as_of}): **{init_gz / 1024:.1f} KB gzip**", "",
             "| group | files | raw | gzip |", "|---|---:|---:|---:|"]
    for k in sorted(groups):
        n, raw, z = groups[k]
        lines.append(f"| {k} | {n} | {raw / 1024 / 1024:.2f} MB | {z / 1024 / 1024:.2f} MB |")
    lines.append("")
    lines.append("permits_public.parquet is zstd-compressed already; its gzip column is its file size.")
    return "\n".join(lines) + "\n", init_gz


# ---------------------------------------------------------------- main

def main(argv=None):
    cfg = load_config()
    sc = cfg["score"]
    base_cfg = sc["BASELINE"]
    t0 = time.time()
    with open(os.path.join(SCORES, "quarters.json"), encoding="utf-8") as f:
        qmeta = json.load(f)
    qs = qmeta["quarters"]
    flags = qmeta["flags"]
    skip = {i for i, q in enumerate(qs) if flags[q]["partial_coverage"]} if sc.get("baseline_skip_partial") else None
    vf_cap = qmeta["value_factor_cap"]
    vf_missing = qmeta["value_factor_missing"]
    views = load_views()

    allrecs = pq.read_table(os.path.join(ROOT, "data", "permits.parquet"), columns=PERMIT_COLS).to_pylist()
    recs = [r for r in allrecs if r["counted"] and r["in_city"] and r["event_date"] and r["h3_r8"]]
    del allrecs
    for r in recs:
        r["quarter"] = qkey(r["event_date"])
    qset = set(qs)
    recs = [r for r in recs if r["quarter"] in qset]
    for r in recs:
        r["month"] = r["event_date"].strftime("%Y-%m")
    months = months_of(qs)
    skip_months = {i for i, m in enumerate(months) if skip and qs.index(month_quarter(m)) in skip}
    td_ids = {r["source_record_id"] for r in teardowns(recs, sc["teardown_rebuild_months"])}

    def names_of(r):
        return [r[k] for k in PRIVATE if r.get(k)]

    tables = {res: pq.read_table(os.path.join(SCORES, f"hex_r{res}.parquet")).to_pylist() for res in RESOLUTIONS}
    nb = pq.read_table(os.path.join(SCORES, "neighborhood.parquet")).to_pylist()
    npu = pq.read_table(os.path.join(SCORES, "npu.parquet")).to_pylist()
    city = pq.read_table(os.path.join(SCORES, "citywide.parquet")).to_pylist()

    stage = OUT + ".part"
    shutil.rmtree(stage, ignore_errors=True)
    os.makedirs(stage)

    hex_counts = {res: write_main_hex(stage, res, tables[res], qs) for res in RESOLUTIONS}
    print("hex: " + ", ".join(f"r{res} {sum(hex_counts[res].values())} cells" for res in RESOLUTIONS)
          + f" over {len(qs)} quarters")
    full = {q for i, q in enumerate(qs) if not (skip and i in skip)}
    bins = {"main": {f"r{res}": {k: pooled_bins(r[k] for r in tables[res] if r["quarter"] in full)
                                 for k in ("count", "value_sum", "weighted")} for res in RESOLUTIONS},
            "views": {}}
    bins["monthly"] = write_monthly(stage, recs, months, sc, vf_cap, vf_missing, skip_months)
    print(f"monthly: {len(months)} months x {len(RESOLUTIONS)} resolutions")
    view_meta = []
    for vid, v in views.items():
        vb = {}
        n = write_view(stage, vid, v, recs, qs, sc, vf_cap, vf_missing, td_ids, base_cfg, skip, vb, months)
        bins["views"][vid] = vb
        view_meta.append({"id": vid, "label": v["label"], "description": v.get("description", ""),
                          "metric": v["metric"], "value_field": v.get("value_field", "default"),
                          "filter": v.get("filter") or {}})
        print(f"view {vid}: {n:,} permits")
    nd = write_details(stage, recs, tables, qs, sc, base_cfg, skip, names_of)
    print(f"detail: {nd} r6 files")

    con = duckdb.connect()
    con.execute("LOAD spatial")
    nf = write_areas(stage, con, "neighborhood", nb, recs, qs, names_of)
    nn = write_areas(stage, con, "npu", npu, recs, qs, names_of)
    write_city(stage, con)
    print(f"transit overlay: {write_transit(stage, con)} features")
    print(f"areas: {nf} neighborhoods, {nn} NPUs")

    write_public_parquet(os.path.join(stage, "permits_public.parquet"), recs, qs, sc, vf_cap,
                         vf_missing, td_ids, names_of)

    qi = {q: i for i, q in enumerate(qs)}
    cw = {k: [0] * len(qs) for k in ("count", "weighted", "value_sum")}
    for row in city:
        if row["quarter"] in qi:
            cw["count"][qi[row["quarter"]]] = row["count"]
            cw["weighted"][qi[row["quarter"]]] = rnd(row["weighted"], 1)
            cw["value_sum"][qi[row["quarter"]]] = rnd(row["value_sum"])
    dims = {}
    for f in ("category", "kind", "work_class", "occupancy_class", "use_type", "event_date_source"):
        dims[f] = sorted(Counter(r[f] for r in recs if r[f]).keys())
    dims["scope_tags"] = sorted({t for r in recs for t in (r["scope_tags"] or [])})
    dims["neighborhood"] = sorted({r["neighborhood"] for r in recs if r["neighborhood"]})
    dims["npu"] = sorted({r["npu"] for r in recs if r["npu"]})
    manifest = {
        "title": "Atlanta Development Activity Map",
        "built": qmeta.get("built"),
        "data_through": qmeta["data_through"],
        "as_of_quarter": qmeta["as_of_quarter"],
        "as_of_month": min(last_full_month(qmeta["data_through"]), months[-1]),
        "months": [{"m": m, "qi": qs.index(month_quarter(m))} for m in months],
        "cutover_date": str(cfg["CUTOVER_DATE"]),
        "covid_period": [str(x) for x in sc["COVID_PERIOD"]],
        "quarters": [{"q": q, "partial_coverage": flags[q]["partial_coverage"],
                      "covid": flags[q]["covid"], "transition": flags[q]["transition"],
                      "citywide_deviation_flag": flags[q].get("citywide_deviation_flag", False)}
                     for q in qs],
        "citywide": cw,
        "resolutions": list(RESOLUTIONS),
        "bins": bins,
        "categories": CATS,
        "metrics": ["count", "value_sum", "weighted", "change", "value_change"],
        "change_labels": {v: k for k, v in LABELS.items()},
        "low_value_coverage": sc["low_value_coverage"],
        "weights": sc["weights"],
        "views": view_meta,
        "dimensions": dims,
        "value_fields": {k: ("value_2026usd" if k == "default" else v) for k, v in VALUE_FIELDS.items()},
        "builder": {"min_baseline_per_year": sc["min_baseline_per_year"],
                    "trailing_quarters": sc["trailing_quarters"], "baseline": base_cfg,
                    "skip_quarters": sorted(qs[i] for i in (skip or []))},
        "files": {"hex": "hex/r{res}/{quarter}.json", "view": "views/{view}/r{res}/{quarter}.json",
                  "view_series": "views/{view}/series_r{res}.json", "detail": "detail/{parent}.json", "hex_month": "hex_m/r{res}/{month}.json",
                  "view_month": "views/{view}/m/r{res}/{month}.json", "intro": "intro_r8.json",
                  "areas": "areas/{name}.json", "area_detail": "area_detail/{level}/{slug}.json",
                  "permits": "permits_public.parquet", "hex_names": "hex_names.json",
                  "methodology": "METHODOLOGY.md"},
        "credits": [{"label": "Data: City of Atlanta",
                     "detail": "Accela Citizen Access building records and the City of Atlanta open data portal"},
                    {"label": "Boundaries: City of Atlanta GIS"},
                    {"label": "CPI-U: U.S. Bureau of Labor Statistics"},
                    {"label": "Geocoding: U.S. Census Bureau"}],
    }
    dump(os.path.join(stage, "manifest.json"), manifest)
    dump(os.path.join(stage, "hex_names.json"), hex_names(recs))
    shutil.copyfile(os.path.join(ROOT, "docs", "METHODOLOGY.md"), os.path.join(stage, "METHODOLOGY.md"))

    swap_dir(stage, OUT)
    report, init_gz = size_report(OUT, qs, qmeta["as_of_quarter"])
    os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
    with open(os.path.join(ROOT, "logs", "export_report.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write(report)
    print(report)
    print(f"export done in {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
