"""Phase 2: quarterly scores per H3 hex (r8, r7), neighborhood, NPU and citywide.

Reads data/permits.parquet (counted records inside the city) and writes data/scores/:
  hex_r8.parquet, hex_r7.parquet, neighborhood.parquet, npu.parquet, citywide.parquet
  quarters.json   per-quarter flags: partial_coverage, covid, transition, citywide deviation
and docs/VALIDATION.md (data coverage, COVID impact, sensitivity of the top hexes).

Run: .venv\\Scripts\\python.exe -m pipeline.score
"""
from __future__ import annotations

import json
import math
import os
import sqlite3
import statistics
import sys
import time
from collections import Counter, defaultdict
from datetime import date, timedelta

import pyarrow as pa
import pyarrow.parquet as pq

from .config import ROOT, load_config

OUT = os.path.join(ROOT, "data", "scores")
DOCS = os.path.join(ROOT, "docs")
CATS = ["NEW_CONSTRUCTION", "DEMOLITION", "MAJOR_RENOVATION", "ADDITION", "TRADE", "OTHER"]


# ---------------------------------------------------------------- quarters

def qkey(d: date) -> str:
    return f"{d.year}Q{(d.month - 1) // 3 + 1}"


def qparse(q: str) -> tuple[int, int]:
    return int(q[:4]), int(q[5])


def qindex(q: str) -> int:
    y, n = qparse(q)
    return y * 4 + n - 1


def qfrom(i: int) -> str:
    return f"{i // 4}Q{i % 4 + 1}"


def qrange(a: str, b: str) -> list[str]:
    return [qfrom(i) for i in range(qindex(a), qindex(b) + 1)]


def qstart(q: str) -> date:
    y, n = qparse(q)
    return date(y, 3 * n - 2, 1)


def qend(q: str) -> date:
    return qstart(qfrom(qindex(q) + 1)) - timedelta(days=1)


# ---------------------------------------------------------------- per-record points

def value_factor(v, scale):
    return 1.0 + math.log10(1.0 + v / scale) if v is not None and v > 0 else 1.0


def percentile(vals, p):
    if not vals:
        return None
    s = sorted(vals)
    k = (len(s) - 1) * p / 100
    f, c = math.floor(k), math.ceil(k)
    return s[f] if f == c else s[f] + (s[c] - s[f]) * (k - f)


def record_points(r, sc, vf_cap, weights=None, use_value=True, vf_missing=None):
    """Weighted points for one permit. A permit without a usable value gets its category's
    median value factor (`vf_missing`), so the index does not swing with value coverage,
    which differs a lot between sources and years."""
    w = (weights or sc["weights"])[r["category"]]
    v = r["value_for_metrics_2026usd"]
    if not use_value:
        vf = 1.0
    elif v is not None and v > 0:
        vf = min(value_factor(v, sc["value_factor_scale"]), vf_cap)
    else:
        vf = (vf_missing or {}).get(r["category"], 1.0)
    pts = w * vf
    if r["category"] == "NEW_CONSTRUCTION" and r["occupancy_class"] == "residential":
        units = r["units_added"] or r["dwelling_units"] or 0
        pts += min(units * sc["unit_bonus_per_unit"], sc["unit_bonus_cap"])
    return pts


# ---------------------------------------------------------------- teardown -> rebuild

def teardowns(recs, months):
    """Demolition then new construction on the same parcel (address fallback) within
    `months`. Returns the NEW_CONSTRUCTION records that complete a teardown."""
    by_site = defaultdict(list)
    for r in recs:
        if r["category"] in ("DEMOLITION", "NEW_CONSTRUCTION"):
            site = (r["parcel_id"] or "").replace(" ", "") or (r["address_norm"] or "").split(",")[0]
            if site:
                by_site[site].append(r)
    out = []
    for site, rs in by_site.items():
        demos = sorted(r["event_date"] for r in rs if r["category"] == "DEMOLITION")
        if not demos:
            continue
        for r in rs:
            if r["category"] != "NEW_CONSTRUCTION":
                continue
            d = r["event_date"]
            if any(x <= d <= x + timedelta(days=int(months * 30.44)) for x in demos):
                out.append(r)
    return out


# ---------------------------------------------------------------- aggregation

def aggregate(recs, key, quarters, sc, vf_cap, td_ids, weights=None, use_value=True, vf_missing=None):
    """area -> quarter -> metrics. Every area gets every quarter (zeros where empty)."""
    cell = defaultdict(lambda: defaultdict(lambda: {"count": 0, "weighted": 0.0, "values": [],
                                                     "value_sum": 0.0, "teardown": 0,
                                                     "by_cat": Counter(), "value_by_cat": Counter()}))
    for r in recs:
        area = key(r)
        if not area:
            continue
        m = cell[area][r["quarter"]]
        m["count"] += 1
        m["weighted"] += record_points(r, sc, vf_cap, weights, use_value, vf_missing)
        m["by_cat"][r["category"]] += 1
        v = r["value_for_metrics_2026usd"]
        if v is not None and v > 0:
            m["values"].append(v)
            m["value_sum"] += v
            m["value_by_cat"][r["category"]] += v
        if r["source_record_id"] in td_ids:
            m["teardown"] += 1
    return cell


def baseline_window(i, qs, base_cfg):
    """Quarter indices in the baseline for the trailing window ending at quarter index i."""
    first_trailing = i - 3
    idx = [j for j in range(len(qs)) if j < first_trailing]
    if base_cfg != "all":
        a, b = (int(x) for x in str(base_cfg).split("-"))
        idx = [j for j in idx if a <= qparse(qs[j])[0] <= b]
    return idx


def series_metrics(series, qs, sc, base_cfg, exclude=None, skip=None):
    """series: list of quarterly values aligned with qs. Returns per-quarter
    (trailing_mean, baseline_mean, change, zscore, label). `exclude` drops quarter
    indices from the baseline (used for the COVID comparison only); `skip` drops quarters
    the archive does not fully cover yet (partial_coverage), whose zeros are missing data."""
    out = []
    t = sc["trailing_quarters"]
    for i in range(len(qs)):
        if i < t - 1:
            out.append((None, None, None, None, "insufficient_history"))
            continue
        trailing = sum(series[i - t + 1:i + 1]) / t
        idx = baseline_window(i, qs, base_cfg)
        if exclude:
            idx = [j for j in idx if j not in exclude]
        if skip:
            idx = [j for j in idx if j not in skip]
        if len(idx) < 4:
            out.append((trailing, None, None, None, "insufficient_history"))
            continue
        vals = [series[j] for j in idx]
        base = sum(vals) / len(vals)
        sd = statistics.pstdev(vals) if len(vals) > 1 else 0.0
        z = (trailing - base) / sd if sd > 0 else None
        if base * 4 < sc["min_baseline_per_year"]:
            out.append((trailing, base, None, z, "new_activity" if trailing > 0 else "no_activity"))
        else:
            out.append((trailing, base, trailing / base, z, "ratio"))
    return out


def build_table(cell, qs, sc, base_cfg, level, areas_acres=None, transition=None, city_change=None,
                skip=None):
    rows = []
    qpos = {q: i for i, q in enumerate(qs)}
    for area, byq in cell.items():
        w = [byq[q]["weighted"] if q in byq else 0.0 for q in qs]
        vs = [byq[q]["value_sum"] if q in byq else 0.0 for q in qs]
        wm = series_metrics(w, qs, sc, base_cfg, skip=skip)
        vm = series_metrics(vs, qs, sc, base_cfg, skip=skip)
        for q in qs:
            i = qpos[q]
            m = byq.get(q)
            cnt = m["count"] if m else 0
            if cnt == 0 and wm[i][0] in (None, 0):
                continue                      # keep the tables sparse
            vals = m["values"] if m else []
            trailing, base, change, z, label = wm[i]
            row = {"level": level, "area": area, "quarter": q, "count": cnt,
                   "weighted": round(w[i], 4), "teardown": m["teardown"] if m else 0,
                   "value_sum": round(vs[i], 2), "value_median": statistics.median(vals) if vals else None,
                   "value_coverage": (len(vals) / cnt) if cnt else None,
                   "low_value_coverage": (len(vals) / cnt) < sc["low_value_coverage"] if cnt else None,
                   "trailing_weighted": trailing, "baseline_weighted": base, "change": change,
                   "change_label": label, "zscore": z, "value_change": vm[i][2],
                   "value_change_label": vm[i][4]}
            if transition and q in transition and change is not None and city_change.get(q):
                row["change_adj"] = change / city_change[q]
            else:
                row["change_adj"] = change
            for c in CATS:
                row[f"count_{c}"] = m["by_cat"][c] if m else 0
                row[f"value_sum_{c}"] = round(m["value_by_cat"][c], 2) if m else 0.0
            if areas_acres is not None:
                acres = areas_acres.get(area)
                row["acres"] = acres
                row["value_per_acre"] = (vs[i] / acres) if acres else None
            rows.append(row)
    return rows


def write(name, rows):
    os.makedirs(OUT, exist_ok=True)
    tmp = os.path.join(OUT, name + ".parquet.part")
    pq.write_table(pa.Table.from_pylist(rows), tmp, compression="zstd")
    os.replace(tmp, os.path.join(OUT, name + ".parquet"))


# ---------------------------------------------------------------- coverage

def tier2_coverage(cfg) -> dict[str, float]:
    """Share of each quarter's days covered by finished tier-2 search windows."""
    db = os.path.join(ROOT, cfg["paths"]["raw_accela"], "checkpoint.sqlite")
    if not os.path.exists(db):
        return {}
    con = sqlite3.connect("file:" + db.replace("\\", "/") + "?mode=ro", uri=True, timeout=30)
    try:
        wins = con.execute("SELECT start, end FROM windows WHERE status IN ('done','empty')").fetchall()
    finally:
        con.close()
    days = set()
    for s, e in wins:
        d0, d1 = date.fromisoformat(s), date.fromisoformat(e)
        days.update(d0 + timedelta(days=k) for k in range((d1 - d0).days + 1))
    cov = Counter(qkey(d) for d in days)
    return {q: n / ((qend(q) - qstart(q)).days + 1) for q, n in cov.items()}


def area_acres(name):
    path = os.path.join(ROOT, "pipeline", "reference", f"{name}.geojson")
    with open(path, encoding="utf-8") as f:
        fc = json.load(f)
    return {ft["properties"].get("NAME"): ft["properties"].get("ACRES") for ft in fc["features"]}


# ---------------------------------------------------------------- main

def load_records():
    t = pq.read_table(os.path.join(ROOT, "data", "permits.parquet"), columns=[
        "source_record_id", "counted", "in_city", "event_date", "event_date_source", "category",
        "occupancy_class", "units_added", "dwelling_units", "value_for_metrics_2026usd",
        "h3_r9", "h3_r8", "h3_r7", "neighborhood", "npu", "parcel_id", "address_norm", "has_detail",
        "in_accela_search", "in_opendata", "kind"])
    return t.to_pylist()


def top_n(table_rows, q, n, field="change"):
    rows = [r for r in table_rows if r["quarter"] == q and r[field] is not None]
    rows.sort(key=lambda r: -r[field])
    return [r["area"] for r in rows[:n]]


def main(argv=None):
    cfg = load_config()
    sc = cfg["score"]
    t0 = time.time()
    allrecs = load_records()
    recs = [r for r in allrecs if r["counted"] and r["in_city"] and r["event_date"] and r["h3_r8"]]
    for r in recs:
        r["quarter"] = qkey(r["event_date"])
    qs = qrange(min(r["quarter"] for r in recs), max(r["quarter"] for r in recs))
    vf_all = [value_factor(r["value_for_metrics_2026usd"], sc["value_factor_scale"])
              for r in recs if r["value_for_metrics_2026usd"]]
    vf_cap = percentile(vf_all, sc["value_factor_cap_pct"]) or 1.0
    vf_missing = {}
    if sc.get("missing_value_factor", "category_median") == "category_median":
        by_cat = defaultdict(list)
        for r in recs:
            v = r["value_for_metrics_2026usd"]
            if v is not None and v > 0:
                by_cat[r["category"]].append(min(value_factor(v, sc["value_factor_scale"]), vf_cap))
        vf_missing = {c: statistics.median(v) for c, v in by_cat.items() if v}
    td = teardowns(recs, sc["teardown_rebuild_months"])
    td_ids = {r["source_record_id"] for r in td}
    base_cfg = sc["BASELINE"]

    # quarter flags
    cov = tier2_coverage(cfg)
    covid = set(qrange(*sc["COVID_PERIOD"]))
    cut_q = qkey(date.fromisoformat(str(cfg["CUTOVER_DATE"])))
    k = sc["transition_quarters"]
    transition = set(qrange(qfrom(qindex(cut_q) - k), qfrom(qindex(cut_q) + k)))
    skip = {i for i, q in enumerate(qs) if cov.get(q, 0.0) < 0.999} if sc.get("baseline_skip_partial", True) else set()
    city = aggregate(recs, lambda r: "Atlanta", qs, sc, vf_cap, td_ids, vf_missing=vf_missing)
    city_w = [city["Atlanta"][q]["weighted"] if q in city["Atlanta"] else 0.0 for q in qs]
    city_m = series_metrics(city_w, qs, sc, base_cfg, skip=skip)
    city_change = {q: city_m[i][2] for i, q in enumerate(qs)}
    qflags = {}
    for i, q in enumerate(qs):
        prev = city_w[max(0, i - 4):i]
        dev = (city_w[i] / (sum(prev) / len(prev)) - 1) if prev and sum(prev) else None
        qflags[q] = {"partial_coverage": cov.get(q, 0.0) < 0.999, "tier2_coverage": round(cov.get(q, 0.0), 3),
                     "covid": q in covid, "transition": q in transition,
                     "citywide_weighted": round(city_w[i], 2),
                     "citywide_deviation": None if dev is None else round(dev, 3),
                     "citywide_deviation_flag": dev is not None and abs(dev) > sc["citywide_deviation_flag"]}

    tables = {}
    for res in sc["h3_resolutions"]:
        cell = aggregate(recs, lambda r, res=res: r[f"h3_r{res}"], qs, sc, vf_cap, td_ids, vf_missing=vf_missing)
        tables[f"hex_r{res}"] = build_table(cell, qs, sc, base_cfg, f"h3_r{res}",
                                            transition=transition, city_change=city_change, skip=skip)
    for name, ref in (("neighborhood", "neighborhoods"), ("npu", "npu")):
        cell = aggregate(recs, lambda r, n=name: r[n], qs, sc, vf_cap, td_ids, vf_missing=vf_missing)
        tables[name] = build_table(cell, qs, sc, base_cfg, name, areas_acres=area_acres(ref),
                                   transition=transition, city_change=city_change, skip=skip)
    tables["citywide"] = build_table(city, qs, sc, base_cfg, "city", skip=skip)
    for name, rows in tables.items():
        for r in rows:
            r.update({f"q_{k2}": v for k2, v in qflags[r["quarter"]].items()
                      if k2 in ("partial_coverage", "covid", "transition")})
        write(name, rows)
    data_through = max(r["event_date"] for r in recs)
    as_of = sc.get("as_of_quarter", "auto")
    if as_of == "auto":
        as_of = qkey(data_through) if qend(qkey(data_through)) <= data_through else qfrom(qindex(qkey(data_through)) - 1)
    meta = {"quarters": qs, "flags": qflags, "as_of_quarter": as_of, "data_through": data_through.isoformat(),
            "value_factor_cap": vf_cap, "value_factor_missing": vf_missing, "teardown_rebuilds": len(td), "records_scored": len(recs),
            "baseline": base_cfg, "built": time.strftime("%Y-%m-%dT%H:%M:%S")}
    with open(os.path.join(OUT, "quarters.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=1, default=str)

    write_validation(cfg, sc, recs, allrecs, qs, qflags, tables, vf_cap, td_ids, as_of, base_cfg, covid, skip,
                     vf_missing)
    print(f"scored {len(recs):,} records into {len(qs)} quarters ({qs[0]}..{qs[-1]}); "
          f"as of {as_of}; {len(td):,} teardown-rebuilds; {time.time() - t0:.0f}s")
    return 0


def write_validation(cfg, sc, recs, allrecs, qs, qflags, tables, vf_cap, td_ids, as_of, base_cfg, covid, skip,
                     vf_missing):
    n = sc["top_n"]
    res = sc["h3_resolutions"][0]
    hex_rows = tables[f"hex_r{res}"]
    L = ["# Validation", "",
         f"Generated by `pipeline/score.py` on {time.strftime('%Y-%m-%d')} from the archive as it "
         f"stood then. Scores are as of **{as_of}** (the last complete quarter). Hex resolution r{res}.",
         "", "## Data coverage", ""]
    counted = [r for r in allrecs if r["counted"]]
    L.append(f"- Counted permits: {len(counted):,}; inside the city with a location: {len(recs):,} "
             f"({len(recs) / len(counted):.1%}).")
    src = Counter(r["event_date_source"] for r in recs)
    L.append("- Event date source: " + ", ".join(f"{k} {v / len(recs):.1%}" for k, v in src.most_common())
             + ". Where no issue date is archived yet, the search-export date stands in.")
    L.append(f"- Records with an archived detail page: {sum(r['has_detail'] for r in recs):,}. Most values "
             "and all issue dates from 2015-01 to 2022-09 will come from detail pages still being archived.")
    withv = [r for r in recs if r["value_for_metrics_2026usd"]]
    L.append(f"- Scored permits with a usable value: {len(withv):,} ({len(withv) / len(recs):.1%}). Permits "
             "without one get their category's median value factor in the weighted index ("
             + ", ".join(f"{c} {v:.2f}" for c, v in sorted(vf_missing.items())) + "); value metrics "
             "(sum, median, coverage) use only real values.")
    part = [q for q in qs if qflags[q]["partial_coverage"]]
    L.append(f"- Quarters with partial tier-2 coverage (flagged `partial_coverage`): {len(part)} of {len(qs)}"
             + (f" ({part[0]} … {part[-1]})" if part else "") + ". They stay in every table, but "
             "baselines skip them (`score.baseline_skip_partial`): an un-archived week reads as zero "
             "activity, which is missing data, not a quiet quarter.")
    L += ["", "Citywide activity by quarter (weighted points; `*` = partial coverage, `C` = COVID period, "
          "`T` = migration transition, `!` = more than "
          f"{sc['citywide_deviation_flag']:.0%} off the trailing year):", "",
          "| Quarter | Permits | Weighted | Value (2026 $M) | Flags |", "|---|---|---|---|---|"]
    city = {r["quarter"]: r for r in tables["citywide"]}
    for q in qs:
        c = city.get(q)
        if not c:
            continue
        f = qflags[q]
        flags = "".join(s for s, on in (("*", f["partial_coverage"]), ("C", f["covid"]),
                                        ("T", f["transition"]), ("!", f["citywide_deviation_flag"])) if on)
        L.append(f"| {q} | {c['count']:,} | {c['weighted']:,.0f} | {c['value_sum'] / 1e6:,.1f} | {flags} |")

    # COVID impact
    L += ["", "## COVID impact", "",
          f"`COVID_PERIOD` is {sc['COVID_PERIOD'][0]}–{sc['COVID_PERIOD'][1]}. These quarters stay in every "
          "metric and in the baseline. Citywide permits by category through the period:", "",
          "| Quarter | " + " | ".join(CATS) + " |", "|---" * (len(CATS) + 1) + "|"]
    lo, hi = qindex(sc["COVID_PERIOD"][0]) - 4, qindex(sc["COVID_PERIOD"][1]) + 4
    for q in qs:
        if lo <= qindex(q) <= hi and q in city:
            L.append(f"| {q}{' (C)' if q in covid else ''} | " +
                     " | ".join(f"{city[q][f'count_{c}']:,}" for c in CATS) + " |")
    # top hexes: change with and without COVID quarters in the baseline
    qpos = {q: i for i, q in enumerate(qs)}
    excl = {qpos[q] for q in covid if q in qpos}
    series = defaultdict(lambda: [0.0] * len(qs))
    for r in hex_rows:
        series[r["area"]][qpos[r["quarter"]]] = r["weighted"]
    i = qpos.get(as_of)
    top = top_n(hex_rows, as_of, n)
    if i is not None and top:
        L += ["", f"Top {n} hexes by change score as of {as_of}, and how their change moves if COVID "
              "quarters were left out of the baseline (transparency only; published numbers keep COVID in):",
              "", "| Hex | Change (published) | Change (no-COVID baseline) | Shift |", "|---|---|---|---|"]
        shifts = []
        for h in top:
            a = series_metrics(series[h], qs, sc, base_cfg, skip=skip)[i][2]
            b = series_metrics(series[h], qs, sc, base_cfg, exclude=excl, skip=skip)[i][2]
            s = (b / a - 1) if a and b else None
            if s is not None:
                shifts.append(s)
            L.append(f"| {h} | {a:.2f} | {'' if b is None else f'{b:.2f}'} | {'' if s is None else f'{s:+.1%}'} |")
        if shifts:
            L.append("")
            L.append(f"Median shift {statistics.median(shifts):+.1%}; largest {max(shifts, key=abs):+.1%}.")
    else:
        L += ["", f"No hex has a change score for {as_of} yet (not enough history in the archive)."]

    # sensitivity
    L += ["", "## Sensitivity of the top hexes", ""]
    variants = {"all weights = 1": ({c: 1 for c in CATS}, True),
                "no value factor": (None, False),
                "weights = 1 and no value factor": ({c: 1 for c in CATS}, False)}
    if i is not None and top:
        L += [f"Overlap of the published top {n} (as of {as_of}) with the top {n} under each variant:", "",
              "| Variant | Overlap |", "|---|---|"]
        overlaps = []
        for name, (wts, use_v) in variants.items():
            cell = aggregate(recs, lambda r: r[f"h3_r{res}"], qs, sc, vf_cap, td_ids, weights=wts,
                             use_value=use_v, vf_missing=vf_missing)
            alt = build_table(cell, qs, sc, base_cfg, "alt", skip=skip)
            alt_top = top_n(alt, as_of, n)
            ov = len(set(top) & set(alt_top))
            overlaps.append(ov)
            L.append(f"| {name} | {ov} of {n} |")
        L.append("")
        if min(overlaps) < n / 2:
            L.append("**The ranking is fragile:** under at least one variant fewer than half of the top hexes "
                     "stay in the top. Read the map's top areas as indicative, not definitive.")
        else:
            L.append("The ranking is reasonably stable: most top hexes stay on top under every variant.")
    L += ["", "## Migration discontinuity", "",
          f"Cutover {cfg['CUTOVER_DATE']}; transition quarters: "
          + ", ".join(q for q in qs if qflags[q]["transition"]) + ". In those quarters the published change "
          "is divided by the citywide change (`change_adj`)."]
    flagged = [q for q in qs if qflags[q]["citywide_deviation_flag"]]
    L.append(f"Quarters where citywide weighted activity is more than {sc['citywide_deviation_flag']:.0%} off "
             "the trailing year: " + (", ".join(f"{q} ({qflags[q]['citywide_deviation']:+.0%})" for q in flagged)
                                      or "none") + ".")
    L.append("Many of these reflect archive coverage (weeks not yet downloaded), not construction.")
    L += ["", "## Teardown → rebuild", "",
          f"{len(td_ids):,} new-construction permits follow a demolition on the same parcel (or address) "
          f"within {sc['teardown_rebuild_months']} months."]
    os.makedirs(DOCS, exist_ok=True)
    with open(os.path.join(DOCS, "VALIDATION.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")


if __name__ == "__main__":
    sys.exit(main())
