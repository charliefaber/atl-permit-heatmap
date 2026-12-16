"""Phase 3: static export for the web app.

Reads data/scores/*.parquet, data/scores/quarters.json and data/permits.parquet and writes
web/public/data/:
  manifest.json                       quarters + flags, months, views, credits, data-through, and
                                      the content-hashed names of every cube file
  cube/{geo}.{hash}.bin               every month of every metric for one geography (r7, r8, r9,
                                      neighborhood, npu) plus the official Phase 2 change scores
                                      per quarter; hexagon outlines for the H3 geographies.
                                      See pipeline/cube.py for the format.
  cube/{geo}-cat.{hash}.bin           the same cells split by category (loaded on demand)
  cube/view-{view}-{geo}.{hash}.bin   one per preset in pipeline/views.yaml
  detail/{parent}.json                top projects per year for each hex; r8/r7 hexes grouped by
                                      their r6 parent, r9 by their r7 parent
  areas/neighborhoods.json, npu.json  simplified boundaries (name, slug, NPU, acres)
  areas/city.json                     city limits outline
  areas/transit.json                  BeltLine, MARTA rail + stations, streetcar (map overlay)
  area_detail/{level}/{slug}.json     top projects per year for one neighborhood / NPU
  permits_public.parquet              public-safe rows for the custom-view builder
and logs/export_report.md with real file sizes (raw and gzip).

The browser sums any window of months from a cube, so time steps, category subsets and color
bins need no more files.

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
import sys
import time
from collections import Counter, defaultdict

import duckdb
import h3
import pyarrow as pa
import pyarrow.parquet as pq
import yaml

from .config import ROOT, load_config
from .cube import CubeWriter, content_name
from .privacy import public_location, scrub_description
from .score import CATS, qkey, record_points, teardowns

SCORES = os.path.join(ROOT, "data", "scores")
OUT = os.path.join(ROOT, "web", "public", "data")
REF = os.path.join(ROOT, "pipeline", "reference")
VIEWS = os.path.join(ROOT, "pipeline", "views.yaml")
LABELS = {"ratio": 0, "new_activity": 1, "no_activity": 2, "insufficient_history": 3}
VALUE_FIELDS = {"default": "value_for_metrics_2026usd",
                "valuation_declared": "valuation_declared_2026usd",
                "valuation_calculated": "valuation_calculated_2026usd",
                "fees_total": "fees_total_2026usd"}
METRICS = ["count", "value_sum", "units_added", "teardown", "weighted"]
TOP_PER_YEAR = 10
RESOLUTIONS = (9, 8, 7)
GEOS = ("r7", "r8", "r9", "neighborhood", "npu")


def detail_parent(h: str) -> str:
    """Detail files hold r8/r7 hexes by r6 parent and r9 hexes by r7 parent (smaller files)."""
    return h3.cell_to_parent(h, 7 if h3.get_resolution(h) == 9 else 6)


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
            # value_median is not here: a median over a window of months needs the raw values,
            # which only the custom-view builder has
            raise ValueError(f"view {vid}: metric must be one of {METRICS}")
        if v.get("value_field", "default") not in VALUE_FIELDS:
            raise ValueError(f"view {vid}: value_field must be one of {list(VALUE_FIELDS)}")
    return views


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


def write_details(out, recs, names_of):
    """detail/{parent}.json: top projects per year per hex (see detail_parent()). The series
    the panel draws come from the cubes."""
    files = defaultdict(dict)
    for res in RESOLUTIONS:
        by = defaultdict(list)
        for r in recs:
            by[r[f"h3_r{res}"]].append(r)
        for h in sorted(by):
            projects = top_projects(by[h], names_of, 5 if res == 9 else TOP_PER_YEAR)
            if projects:
                files[detail_parent(h)].setdefault(f"r{res}", {})[h] = {"projects": projects}
    for p, doc in files.items():
        dump(os.path.join(out, "detail", f"{p}.json"), doc)
    return len(files)


# ---------------------------------------------------------------- cubes

CORE = ("n", "w", "v", "nv", "td", "u")


def record_vector(r, sc, vf_cap, vf_missing, td_ids):
    """(count, weighted points, value, has value, teardown, units) for one permit."""
    v = r["value_for_metrics_2026usd"]
    has = v is not None and v > 0
    return (1, record_points(r, sc, vf_cap, None, True, vf_missing), v if has else 0.0,
            1 if has else 0, 1 if r["source_record_id"] in td_ids else 0, r["units_added"] or 0)


def view_value(r, metric, vcol, vec):
    """The metric a preset view maps, for one permit (vec = record_vector(r))."""
    if metric == "count":
        return 1
    if metric == "value_sum":
        v = r[vcol]
        return v if v is not None and v > 0 else 0
    if metric == "units_added":
        return r["units_added"] or 0
    if metric == "teardown":
        return vec[4]
    if metric == "weighted":
        return vec[1]
    raise ValueError(metric)


def geo_key(r, geo):
    return r[f"h3_{geo}"] if geo[0] == "r" and geo[1:].isdigit() else r[geo]


def _accumulate(recs, geo, kidx, mi, M, width, add):
    """{cell: [sums]} where add(r, row) adds one permit into its cell's row."""
    acc = {}
    for r in recs:
        k = geo_key(r, geo)
        if k is None or k not in kidx:
            continue
        c = kidx[k] * M + mi[r["month"]]
        row = acc.get(c)
        if row is None:
            row = acc[c] = [0.0] * width
        add(r, row)
    return acc


def _emit(out, stem, cw):
    data = cw.to_bytes()
    name = content_name(stem, data)
    path = os.path.join(out, "cube", name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return f"cube/{name}"


def _hex_meta(keys, recs, geo):
    """Outline vertices, the most common neighborhood (label) and the detail-file parent."""
    coords = []
    for h in keys:
        b = [(lng, lat) for lat, lng in h3.cell_to_boundary(h)]
        b += [b[-1]] * (6 - len(b))  # pentagons (none in Atlanta) padded to six vertices
        for lng, lat in b[:6]:
            coords += [lng, lat]
    names = defaultdict(Counter)
    for r in recs:
        if r["neighborhood"]:
            names[geo_key(r, geo)][r["neighborhood"]] += 1
    label_of = {h: sorted(c.items(), key=lambda kv: (-kv[1], kv[0]))[0][0] for h, c in names.items()}
    label_list = sorted(set(label_of.values()))
    li = {n: i for i, n in enumerate(label_list)}
    parents = [detail_parent(h) for h in keys]
    plist = sorted(set(parents))
    pi = {p: i for i, p in enumerate(plist)}
    meta = {"label_names": label_list, "labels": [li.get(label_of.get(h), -1) for h in keys],
            "parent_names": plist, "parents": [pi[p] for p in parents]}
    return coords, meta


def write_cubes(out, recs, vecs, months, qs, tables, views, sc, td_ids):
    """cube/{geo}, cube/{geo}-cat and cube/view-{view}-{geo}. Returns the manifest entries."""
    M, Q = len(months), len(qs)
    mi = {m: i for i, m in enumerate(months)}
    qi = {q: i for i, q in enumerate(qs)}
    ci = {c: i for i, c in enumerate(CATS)}
    cubes, view_cubes, stats = {}, defaultdict(dict), {}
    for geo in GEOS:
        table = tables[geo]
        keys = sorted({k for r in recs if (k := geo_key(r, geo))} | {row["area"] for row in table})
        kidx = {k: i for i, k in enumerate(keys)}

        def add_core(r, row):
            vec = vecs[id(r)]
            for j in range(6):
                row[j] += vec[j]
            b = 6 + 4 * ci[r["category"]]
            row[b] += 1
            row[b + 1] += vec[1]
            row[b + 2] += vec[2]
            row[b + 3] += vec[3]

        acc = _accumulate(recs, geo, kidx, mi, M, 6 + 4 * len(CATS), add_core)
        pos = sorted(acc)
        rows = [acc[c] for c in pos]
        meta = {"categories": CATS}
        coords = None
        if geo[0] == "r":
            coords, hm = _hex_meta(keys, recs, geo)
            meta.update(hm)
        core = CubeWriter(geo, keys, M, Q, meta)
        core.cells(pos)
        for j, name in enumerate(CORE):
            core.field(name, (row[j] for row in rows), scale=100 if name == "w" else None)
        # official Phase 2 change scores (transition-normalized), per quarter
        chg = [None] * (len(keys) * Q)
        vchg = [None] * (len(keys) * Q)
        chl = [3] * (len(keys) * Q)
        vchl = [3] * (len(keys) * Q)
        for row in table:
            if row["quarter"] not in qi:
                continue
            x = kidx[row["area"]] * Q + qi[row["quarter"]]
            chg[x] = rnd(row["change_adj"], 4)
            vchg[x] = rnd(row["value_change"], 4)
            chl[x] = LABELS.get(row["change_label"], 3)
            vchl[x] = LABELS.get(row["value_change_label"], 3)
        core.nullable("chg", chg, 10000)
        core.codes("chl", chl)
        core.nullable("vchg", vchg, 10000)
        core.codes("vchl", vchl)
        if coords:
            core.verts(coords)
        cat = CubeWriter(geo, keys, M, Q, {"categories": CATS, "nnz": len(pos)})
        for c in CATS:
            b = 6 + 4 * ci[c]
            for j, name in enumerate(("n", "w", "v", "nv")):
                cat.field(f"{name}.{c}", (row[b + j] for row in rows), scale=100 if name == "w" else None)
        cubes[geo] = {"core": _emit(out, geo, core), "cat": _emit(out, f"{geo}-cat", cat)}
        stats[geo] = (len(keys), len(pos))

        for vid, v in views.items():
            metric = v["metric"]
            vcol = VALUE_FIELDS[v.get("value_field", "default")]
            filt = v.get("filter")
            sel = [r for r in recs if match(r, filt)]

            def add_view(r, row, metric=metric, vcol=vcol):
                vec = vecs[id(r)]
                val = r[vcol]
                row[0] += view_value(r, metric, vcol, vec)
                row[1] += 1
                row[2] += 1 if val is not None and val > 0 else 0

            vacc = _accumulate(sel, geo, kidx, mi, M, 3, add_view)
            vpos = sorted(vacc)
            vw = CubeWriter(geo, keys, M, Q, {"view": vid, "metric": metric})
            vw.cells(vpos)
            vw.field("x", (vacc[c][0] for c in vpos), scale=100 if metric == "weighted" else None)
            vw.field("n", (vacc[c][1] for c in vpos))
            vw.field("nv", (vacc[c][2] for c in vpos))
            view_cubes[vid][geo] = _emit(out, f"view-{vid}-{geo}", vw)
    return cubes, dict(view_cubes), stats


def write_areas(out, con, level, recs, names_of):
    """areas/{level}.json (GeoJSON; the series are in the cubes) and
    area_detail/{level}/{slug}.json."""
    fname = {"neighborhood": "neighborhoods", "npu": "npu"}[level]
    src = os.path.join(REF, f"{fname}.geojson").replace("\\", "/")
    geoms = con.execute(f"""
        SELECT NAME, NPU, ACRES, ST_AsGeoJSON(ST_SimplifyPreserveTopology(geom, 0.00015))
        FROM ST_Read('{src}') ORDER BY NAME""").fetchall()
    feats = []
    for name, npu, acres, gj in geoms:
        geom = json.loads(gj)
        feats.append({"type": "Feature", "geometry": _round_coords(geom),
                      "properties": {"name": name, "slug": slug(name), "npu": npu,
                                     "acres": rnd(acres, 1)}})
    dump(os.path.join(out, "areas", f"{fname}.json"),
         {"type": "FeatureCollection", "level": level, "features": feats})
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


# ---------------------------------------------------------------- size report

def size_report(out, cubes):
    def gz(p):
        with open(p, "rb") as f:
            b = f.read()
        return len(b) if p.endswith((".parquet", ".bin")) else len(gzip.compress(b, 9))
    groups = defaultdict(lambda: [0, 0, 0])
    for dp, _, fs in os.walk(out):
        for fn in fs:
            p = os.path.join(dp, fn)
            rel = os.path.relpath(p, out).replace("\\", "/")
            key = rel.split("/")[0]
            if key == "cube":
                key = "cube (views)" if fn.startswith("view-") else "cube (categories)" if "-cat." in fn else "cube"
            g = groups[key]
            g[0] += 1
            g[1] += os.path.getsize(p)
            g[2] += gz(p)
    initial = [os.path.join(out, "manifest.json"), os.path.join(out, cubes["r8"]["core"])]
    init_gz = sum(gz(p) for p in initial)
    lines = ["# Export report", "", "Sizes are of the data files only; the JS bundle is reported by",
             "`npm run build`. Cube files are gzip-compressed by the export (their gzip column is",
             "their file size).", "",
             f"Initial data load (manifest + r8 cube, every month): **{init_gz / 1024:.1f} KB gzip**", "",
             "| group | files | raw | gzip |", "|---|---:|---:|---:|"]
    for k in sorted(groups):
        n, raw, z = groups[k]
        lines.append(f"| {k} | {n} | {raw / 1024 / 1024:.2f} MB | {z / 1024 / 1024:.2f} MB |")
    lines.append("")
    lines.append("| cube | file | size |")
    lines.append("|---|---|---:|")
    for geo, f in cubes.items():
        for part in ("core", "cat"):
            lines.append(f"| {geo} {part} | `{f[part]}` | {os.path.getsize(os.path.join(out, f[part])) / 1024:.0f} KB |")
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
    td_ids = {r["source_record_id"] for r in teardowns(recs, sc["teardown_rebuild_months"])}

    def names_of(r):
        return [r[k] for k in PRIVATE if r.get(k)]

    tables = {f"r{res}": pq.read_table(os.path.join(SCORES, f"hex_r{res}.parquet")).to_pylist()
              for res in RESOLUTIONS}
    tables["neighborhood"] = pq.read_table(os.path.join(SCORES, "neighborhood.parquet")).to_pylist()
    tables["npu"] = pq.read_table(os.path.join(SCORES, "npu.parquet")).to_pylist()
    city = pq.read_table(os.path.join(SCORES, "citywide.parquet")).to_pylist()

    stage = OUT + ".part"
    shutil.rmtree(stage, ignore_errors=True)
    os.makedirs(stage)

    vecs = {id(r): record_vector(r, sc, vf_cap, vf_missing, td_ids) for r in recs}
    cubes, view_cubes, stats = write_cubes(stage, recs, vecs, months, qs, tables, views, sc, td_ids)
    print("cubes: " + ", ".join(f"{g} {k} keys / {n} cells" for g, (k, n) in stats.items())
          + f" over {len(months)} months")
    view_meta = []
    for vid, v in views.items():
        view_meta.append({"id": vid, "label": v["label"], "description": v.get("description", ""),
                          "metric": v["metric"], "value_field": v.get("value_field", "default"),
                          "filter": v.get("filter") or {}})
    nd = write_details(stage, recs, names_of)
    print(f"detail: {nd} files")

    con = duckdb.connect()
    con.execute("LOAD spatial")
    nf = write_areas(stage, con, "neighborhood", recs, names_of)
    nn = write_areas(stage, con, "npu", recs, names_of)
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
        "geographies": list(GEOS),
        "cubes": cubes,
        "view_cubes": view_cubes,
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
        "files": {"detail": "detail/{parent}.json", "areas": "areas/{name}.json",
                  "area_detail": "area_detail/{level}/{slug}.json",
                  "permits": "permits_public.parquet", "methodology": "METHODOLOGY.md"},
        "credits": [{"label": "Data: City of Atlanta",
                     "detail": "Accela Citizen Access building records and the City of Atlanta open data portal"},
                    {"label": "Boundaries: City of Atlanta GIS"},
                    {"label": "CPI-U: U.S. Bureau of Labor Statistics"},
                    {"label": "Geocoding: U.S. Census Bureau"}],
    }
    dump(os.path.join(stage, "manifest.json"), manifest)
    shutil.copyfile(os.path.join(ROOT, "docs", "METHODOLOGY.md"), os.path.join(stage, "METHODOLOGY.md"))

    swap_dir(stage, OUT)
    report, init_gz = size_report(OUT, cubes)
    os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
    with open(os.path.join(ROOT, "logs", "export_report.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write(report)
    print(report)
    print(f"export done in {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
