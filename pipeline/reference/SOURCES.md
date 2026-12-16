# Reference files

Downloaded 2026-12-16 by `pipeline/fetch_reference.py`.

| File | Source |
|---|---|
| city_limits.geojson | City of Atlanta DPCD, https://gis.atlantaga.gov/dpcd/rest/services/OpenDataService1/MapServer/1 (Atlanta City Limits) |
| council_districts.geojson | https://gis.atlantaga.gov/dpcd/rest/services/OpenDataService1/MapServer/2 (City Council Districts) |
| neighborhoods.geojson | https://gis.atlantaga.gov/dpcd/rest/services/OpenDataService1/MapServer/3 (Neighborhoods, official) |
| npu.geojson | https://gis.atlantaga.gov/dpcd/rest/services/OpenDataService1/MapServer/4 (NPU) |
| zip.geojson | https://gis.atlantaga.gov/dpcd/rest/services/OpenDataService1/MapServer/6 (USPSZip) |
| marta_rail_stations.geojson | City of Atlanta DPCD, https://gis.atlantaga.gov/dpcd/rest/services/ReferenceData/Transportation/MapServer/0 (MARTARailStations), downloaded 2026-12-16 |
| marta_rail_lines.geojson | https://gis.atlantaga.gov/dpcd/rest/services/ReferenceData/Transportation/MapServer/1 (MARTARailLines), downloaded 2026-12-16 |
| beltline_trails.geojson | https://gis.atlantaga.gov/dpcd/rest/services/ReferenceData/Transportation/MapServer/2 (BeltLineTrails), downloaded 2026-12-16 |
| streetcar.geojson | https://gis.atlantaga.gov/dpcd/rest/services/ReferenceData/Transportation/MapServer/3 (StreetCarLine), downloaded 2026-12-16 |
| cpi_u_annual.csv | BLS CPI-U U.S. city average, all items, NSA (CUUR0000SA0); annual mean of the monthly values published (BLS skipped some months, e.g. during the 2025 federal shutdown; `months` gives the count). `partial_year` marks a year with fewer than 12 months published. |

Fields kept: NAME, NPU, ACRES, GEOTYPE. Coordinates are WGS84 (EPSG:4326), 6 decimals.
