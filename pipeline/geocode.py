"""Address normalization, geocoding and area assignment.

Order (SPEC Phase 1): source coordinates first (open data), then the US Census batch
geocoder (free, no key) for the rest, cached in data/geocode_cache.parquet so an address
is sent at most once. Area fields come from the official City of Atlanta boundary files
in pipeline/reference (point-in-polygon in DuckDB spatial).
"""
from __future__ import annotations

import csv
import io
import os
import re
import time

import duckdb
import h3
import pyarrow as pa
import pyarrow.parquet as pq
import requests
import usaddress
from scourgify import normalize_address_record

from .config import ROOT

REF = os.path.join(ROOT, "pipeline", "reference")
CACHE = os.path.join(ROOT, "data", "geocode_cache.parquet")
CENSUS_URL = "https://geocoding.geo.census.gov/geocoder/locations/addressbatch"
UA = {"User-Agent": "atl-permit-heatmap/0.1 (research)"}

_ZIP = re.compile(r"\b(3\d{4})(?:-\d{4})?\b")
_DIRS = {"N", "S", "E", "W", "NE", "NW", "SE", "SW"}


# ---------------------------------------------------------------- normalization

def split_address(raw: str | None) -> dict:
    """Parse an address into parts. Never raises; unparseable -> mostly None."""
    out = {"address_norm": None, "house_number": None, "street": None, "zip": None,
           "city": None}
    if not raw:
        return out
    s = re.sub(r"\s+", " ", str(raw).replace("*", " ")).strip(" ,")
    m = _ZIP.search(s)
    out["zip"] = m.group(1) if m else None
    try:
        rec = normalize_address_record(s)
        line1 = rec.get("address_line_1") or ""
        out["address_norm"] = ", ".join(x for x in (line1, rec.get("city"), rec.get("state"),
                                                    rec.get("postal_code")) if x)
        out["city"] = rec.get("city")
        out["zip"] = (rec.get("postal_code") or out["zip"] or "")[:5] or None
    except Exception:
        line1 = s.split(",")[0]
        out["address_norm"] = s.upper()
    try:
        tags, _ = usaddress.tag(line1 or s)
        num = tags.get("AddressNumber")
        street = " ".join(x for x in (tags.get("StreetNamePreDirectional"), tags.get("StreetName"),
                                      tags.get("StreetNamePostType"),
                                      tags.get("StreetNamePostDirectional")) if x)
    except usaddress.RepeatedLabelError:
        parts = (line1 or s).split(" ", 1)
        num, street = (parts[0], parts[1]) if len(parts) == 2 else (None, line1)
    out["house_number"] = num
    out["street"] = street or None
    return out


def _title_street(street: str) -> str:
    words = []
    for w in street.split():
        words.append(w.upper() if w.upper() in _DIRS else w.capitalize())
    return " ".join(words)


def block_label(house_number: str | None, street: str | None) -> str | None:
    """'742 BROOKLINE ST SW' -> '700 block Brookline St SW' (house number floored to 100)."""
    if not street:
        return None
    m = re.match(r"\d+", str(house_number or ""))
    if not m:
        return _title_street(street)
    return f"{int(m.group(0)) // 100 * 100} block {_title_street(street)}"


# ---------------------------------------------------------------- Census batch

def load_cache() -> dict:
    if not os.path.exists(CACHE):
        return {}
    t = pq.read_table(CACHE).to_pylist()
    return {r["key"]: r for r in t}


def save_cache(cache: dict):
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    tmp = CACHE + ".part"
    pq.write_table(pa.Table.from_pylist(list(cache.values())), tmp, compression="zstd")
    os.replace(tmp, CACHE)


def census_batch(rows: list[tuple[str, str, str, str]], timeout=900) -> dict:
    """rows: (key, street, city, zip). Returns key -> result dict."""
    buf = io.StringIO()
    w = csv.writer(buf)
    for i, (key, street, city, zip_) in enumerate(rows):
        w.writerow([i, street, city or "Atlanta", "GA", zip_ or ""])
    files = {"addressFile": ("batch.csv", buf.getvalue(), "text/csv")}
    r = requests.post(CENSUS_URL, headers=UA, timeout=timeout,
                      data={"benchmark": "Public_AR_Current"}, files=files)
    r.raise_for_status()
    out = {}
    now = time.strftime("%Y-%m-%d")
    for rec in csv.reader(io.StringIO(r.text)):
        if not rec or not rec[0].isdigit():
            continue
        key = rows[int(rec[0])][0]
        match = rec[2] if len(rec) > 2 else ""
        lat = lon = None
        if match == "Match" and len(rec) > 5 and "," in rec[5]:
            x, y = rec[5].split(",")
            lon, lat = float(x), float(y)
        out[key] = {"key": key, "lat": lat, "lon": lon,
                    "quality": ("census_" + rec[3].lower()) if match == "Match" else
                               ("census_tie" if match == "Tie" else "census_no_match"),
                    "matched_address": rec[4] if match == "Match" and len(rec) > 4 else None,
                    "geocoded_at": now}
    for key, *_ in rows:   # rows the service dropped count as no match
        out.setdefault(key, {"key": key, "lat": None, "lon": None, "quality": "census_no_match",
                             "matched_address": None, "geocoded_at": now})
    return out


def geocode_missing(todo: list[tuple[str, str, str, str]], cache: dict, batch=2500, log=print):
    """Send uncached addresses to the Census geocoder in batches; the cache is saved
    after every batch so an interrupted run loses nothing."""
    todo = [t for t in dict.fromkeys(todo) if t[0] not in cache]
    for i in range(0, len(todo), batch):
        chunk = todo[i:i + batch]
        for attempt in range(3):
            try:
                cache.update(census_batch(chunk))
                break
            except requests.RequestException as e:
                log(f"  census batch failed ({e}); retry {attempt + 1}/3 in 60s")
                time.sleep(60)
        else:
            log("  census geocoder unavailable; stopping (cached results kept)")
            break
        save_cache(cache)
        log(f"  census: {min(i + batch, len(todo)):,}/{len(todo):,} addresses")
        time.sleep(2)
    return cache


# ---------------------------------------------------------------- areas and H3

def assign_areas(points: list[tuple[str, float, float]]) -> dict:
    """points: (id, lat, lon) -> id -> {in_city, neighborhood, npu, council_district, zip_area}."""
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial;")
    con.execute("CREATE TABLE pts(id VARCHAR, lat DOUBLE, lon DOUBLE)")
    con.executemany("INSERT INTO pts VALUES (?, ?, ?)", points)
    con.execute("ALTER TABLE pts ADD COLUMN g GEOMETRY; UPDATE pts SET g = ST_Point(lon, lat)")
    layers = {"city": "city_limits", "neighborhood": "neighborhoods", "npu": "npu",
              "council_district": "council_districts", "zip_area": "zip"}
    for name, f in layers.items():
        con.execute(f"CREATE TABLE {name} AS SELECT NAME AS name, geom FROM "
                    f"ST_Read('{os.path.join(REF, f + '.geojson').replace(chr(92), '/')}')")
    out = {pid: {"in_city": False, "neighborhood": None, "npu": None,
                 "council_district": None, "zip_area": None} for pid, _, _ in points}
    for name in layers:
        rows = con.execute(f"SELECT p.id, min(n.name) FROM pts p JOIN {name} n "
                           f"ON ST_Contains(n.geom, p.g) GROUP BY p.id").fetchall()
        for pid, val in rows:
            if name == "city":
                out[pid]["in_city"] = True
            else:
                out[pid][name] = val
    con.close()
    return out


def h3_cells(lat, lon) -> dict:
    if lat is None or lon is None:
        return {"h3_r9": None, "h3_r8": None, "h3_r7": None}
    return {f"h3_r{r}": h3.latlng_to_cell(lat, lon, r) for r in (9, 8, 7)}
