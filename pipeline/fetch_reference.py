"""One-time download of the static reference files committed to pipeline/reference/.

- City of Atlanta boundaries from the city's DPCD open-data map service
  (gis.atlantaga.gov, OpenDataService1): city limits, council districts,
  neighborhoods, NPUs, USPS ZIP areas. Saved as GeoJSON (WGS84) with only the fields
  we use (NAME, NPU, ACRES) to keep the repo small.
- CPI-U, U.S. city average, all items, not seasonally adjusted (BLS series
  CUUR0000SA0), annual averages computed from the monthly values of the public API
  (v1, no key). The current year is a partial-year average and is flagged.

Run: .venv\\Scripts\\python.exe -m pipeline.fetch_reference   (about 15 requests)
"""
from __future__ import annotations

import csv
import json
import os
import sys
import time
from datetime import date

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
REF = os.path.join(HERE, "reference")
UA = {"User-Agent": "atl-permit-heatmap/0.1 (research)"}
DPCD = "https://gis.atlantaga.gov/dpcd/rest/services/OpenDataService1/MapServer"
LAYERS = {1: "city_limits", 2: "council_districts", 3: "neighborhoods", 4: "npu", 6: "zip"}
KEEP = ["NAME", "NPU", "ACRES", "GEOTYPE"]
# Map overlays: City of Atlanta DPCD transportation reference layers (BeltLine, MARTA, streetcar).
TRANSPORT = "https://gis.atlantaga.gov/dpcd/rest/services/ReferenceData/Transportation/MapServer"
TRANSIT_LAYERS = {
    0: ("marta_rail_stations", ["STATION", "STN_CODE"]),
    1: ("marta_rail_lines", ["SHORTNAME", "LONGNAME", "ROUTECOLOR"]),
    2: ("beltline_trails", ["NAME", "STATUS", "TYPE", "MILES"]),
    3: ("streetcar", ["NAME", "STATUS", "TYPE"]),
}


def fetch_layer(layer_id: int, service: str = DPCD, keep: list[str] = KEEP) -> dict:
    feats, offset = [], 0
    while True:
        r = requests.get(f"{service}/{layer_id}/query", headers=UA, timeout=120, params={
            "where": "1=1", "outFields": "*", "outSR": 4326, "f": "geojson",
            "resultOffset": offset, "resultRecordCount": 1000, "geometryPrecision": 6})
        r.raise_for_status()
        page = r.json().get("features", [])
        feats.extend(page)
        if len(page) < 1000:
            break
        offset += len(page)
        time.sleep(1)
    for f in feats:
        f["properties"] = {k: v for k, v in (f.get("properties") or {}).items() if k in keep}
    return {"type": "FeatureCollection", "features": feats}


def fetch_cpi(first_year=1999) -> list[dict]:
    this_year = date.today().year
    monthly: dict[int, list[float]] = {}
    for start in range(first_year, this_year + 1, 10):
        end = min(start + 9, this_year)
        r = requests.post("https://api.bls.gov/publicAPI/v1/timeseries/data/", headers=UA,
                          json={"seriesid": ["CUUR0000SA0"], "startyear": str(start),
                                "endyear": str(end)}, timeout=120)
        r.raise_for_status()
        j = r.json()
        if j.get("status") != "REQUEST_SUCCEEDED":
            raise RuntimeError(j.get("message"))
        for row in j["Results"]["series"][0]["data"]:
            if row["period"].startswith("M") and row["period"] != "M13" and row["value"].replace(".", "", 1).isdigit():
                monthly.setdefault(int(row["year"]), []).append(float(row["value"]))
        time.sleep(2)
    return [{"year": y, "cpi_u": round(sum(v) / len(v), 3), "months": len(v),
             "partial_year": len(v) < 12} for y, v in sorted(monthly.items())]


def fetch_transit():
    for lid, (name, keep) in TRANSIT_LAYERS.items():
        fc = fetch_layer(lid, TRANSPORT, keep)
        with open(os.path.join(REF, f"{name}.geojson"), "w", encoding="utf-8") as f:
            json.dump(fc, f, separators=(",", ":"))
        print(name, len(fc["features"]))
        time.sleep(1)


def main(argv=None):
    """`--only transit` refreshes just the BeltLine/MARTA/streetcar overlays."""
    argv = sys.argv[1:] if argv is None else argv
    os.makedirs(REF, exist_ok=True)
    fetch_transit()
    if argv[:2] == ["--only", "transit"]:
        return
    for lid, name in LAYERS.items():
        fc = fetch_layer(lid)
        with open(os.path.join(REF, f"{name}.geojson"), "w", encoding="utf-8") as f:
            json.dump(fc, f, separators=(",", ":"))
        print(name, len(fc["features"]))
        time.sleep(1)
    rows = fetch_cpi()
    with open(os.path.join(REF, "cpi_u_annual.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["year", "cpi_u", "months", "partial_year"])
        w.writeheader()
        w.writerows(rows)
    print("cpi years", rows[0]["year"], "-", rows[-1]["year"])
    with open(os.path.join(REF, "SOURCES.md"), "w", encoding="utf-8") as f:
        f.write(f"""# Reference files

Downloaded {date.today().isoformat()} by `pipeline/fetch_reference.py`.

| File | Source |
|---|---|
| city_limits.geojson | City of Atlanta DPCD, {DPCD}/1 (Atlanta City Limits) |
| council_districts.geojson | {DPCD}/2 (City Council Districts) |
| neighborhoods.geojson | {DPCD}/3 (Neighborhoods, official) |
| npu.geojson | {DPCD}/4 (NPU) |
| zip.geojson | {DPCD}/6 (USPSZip) |
| marta_rail_stations.geojson | City of Atlanta DPCD, {TRANSPORT}/0 (MARTARailStations) |
| marta_rail_lines.geojson | {TRANSPORT}/1 (MARTARailLines) |
| beltline_trails.geojson | {TRANSPORT}/2 (BeltLineTrails) |
| streetcar.geojson | {TRANSPORT}/3 (StreetCarLine) |
| cpi_u_annual.csv | BLS CPI-U U.S. city average, all items, NSA (CUUR0000SA0); annual mean of the monthly values published (BLS skipped some months, e.g. during the 2025 federal shutdown; `months` gives the count). `partial_year` marks a year with fewer than 12 months published. |

Boundary fields kept: {", ".join(KEEP)}; transit layers keep the fields listed in `TRANSIT_LAYERS`. Coordinates are WGS84 (EPSG:4326), 6 decimals.
""")


if __name__ == "__main__":
    main()
