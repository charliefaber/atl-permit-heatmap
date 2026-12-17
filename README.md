# Atlanta development activity map

Every City of Atlanta building permit since 1999, mapped month by month: where building
happens, how it has moved, and where it is picking up relative to each area's own history.

**[Open the map](https://charliefaber.com/atl-permits/)** ·
[Blog post](https://charliefaber.com/blog/2026/12/16/atlanta-building-permits-mapped/) ·
[Methodology](docs/METHODOLOGY.md)

![The map showing permits per grid cell for July 2023 to June 2024](docs/screenshot.png)

## What it does

- Shows about 845,000 issued permits from October 1999 to December 2026 on a grid or by
  neighborhood, by count, reported value or change against the area's long-run average.
- Filters by permit type: new construction, demolition, renovation, addition, trade work and other.
- Plays back through time with a 12-month window and lists the neighborhoods that lead or moved most.
- Embeds in any page as a web component (`<atl-permit-map>`) or an iframe. See [docs/EMBED.md](docs/EMBED.md).

## How it works

The public site is static files only: no backend, no API keys, no analytics.

```
Accela permit portal ──► archive ──► parse ──► merge + geocode ──► score ──► export ──► static map
City open data ────────┘           (classify)  (Census geocoder)  (H3 grid,   (binary   (MapLibre,
                                                                  baselines)  cubes)    TypeScript)
```

- **Archive** (`pipeline/archive_accela.py`). A resumable, rate-limited Playwright script saved
  about 1.4 million public search results week by week, with checkpoints in SQLite, so runs can
  stop and restart without losing work.
- **Parse and classify** (`pipeline/parse.py`, `pipeline/crosswalk.yaml`). Normalizes 27 years of
  record formats, including legacy ID prefixes from the 2009 system conversion, and maps
  about 150 record types into six categories. Licenses, complaints and permits never issued are left out.
- **Merge and geocode** (`pipeline/merge.py`, `pipeline/geocode.py`). Joins the archive with the
  city's open data, then places each permit by its coordinates or, failing that, the US Census
  geocoder (results cached).
- **Score** (`pipeline/score.py`). Aggregates to H3 hexagons at three resolutions and to city
  neighborhoods; computes each area's long-run baseline. [docs/VALIDATION.md](docs/VALIDATION.md)
  reports coverage, COVID and system-switch effects, and how stable the top areas are.
- **Export** (`pipeline/export.py`). Writes compact binary "cubes" (sparse area × month arrays)
  so the browser can compute any time window, filter and ranking without a server. People's names
  and free-text descriptions are never exported; residential addresses appear only as a block.
- **Map** (`web/`). TypeScript and MapLibre GL in a shadow-DOM web component. The grid is a heatmap
  at every zoom, and change scores get one heat layer per direction. Color steps are log-spaced from
  the typical area to the busiest 2%, and fixed across all years, so a color means the same
  amount in 2005 as in 2025.

## Running it

Requires Python 3.12 with [uv](https://docs.astral.sh/uv/), Node 20+, and `make`.

```sh
make setup        # Python deps and Playwright's Chromium
make snapshot     # city open-data snapshot
make archive      # permit portal archive (slow by design; resumable)
make build        # parse, merge, score, export
make dev          # map at http://localhost:5173/
make test         # 379 tests
make site         # static build in web/dist/
```

The raw archive is not in this repository. `make docker` serves the static build with nginx
at http://localhost:8080/.

## Data and limits

Sources: City of Atlanta (Accela Citizen Access, the open-data portal, Department of City
Planning GIS), the US Census Bureau geocoder, US Bureau of Labor Statistics CPI and
OpenStreetMap via OpenFreeMap. Permits record what was approved, not what was built or why.
Values are self-reported and present on only about 4% of permits so far. In 2026 the city moved to a new
permit system, so the most recent months are incomplete. The [methodology](docs/METHODOLOGY.md)
covers every rule and threshold.
