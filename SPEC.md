# Atlanta Development Activity Map — Project Spec (v2)

An interactive explorer map of building permit activity across the City of
Atlanta: where development is concentrated, how it has moved over time, and
where it is accelerating relative to each area's own history.

**Audience & tone: neutral data journalism.** Show the evidence, explain the
method, and let readers draw conclusions. UI copy says "development activity"
and "change vs. baseline", not "gentrification", "hot zones" or "risk". The
blog post around the map is where interpretation happens. The app itself stays
descriptive.

**Scope for v1:** permits only (no Census or property-sales layers), City of
Atlanta limits only, one explorer map (no guided story mode).

**Destination:** embedded in my blog, charliefaber.com, which is built with a
static site generator.

## Hard constraints
- Everything public builds to static files: no backend, no server database
  (in-browser DuckDB-WASM over static parquet is fine), no paid API keys, no
  analytics or trackers.
- Heavy work (scraping, parsing, scoring) runs on my machine.
- Ask before adding anything with a runtime cost, an API key, or a new paid
  service.
- Commit after each phase. Maintain `PROGRESS.md` (done / next / open
  questions / decisions made). Any new session starts by reading SPEC.md and
  PROGRESS.md.
- When something in this spec turns out to be wrong for the real data, record
  the deviation and the reason in `PROGRESS.md` under "Decisions".

---

## Context: permit system migration (time-sensitive)

The City of Atlanta cuts over from **Accela Citizen Access** to **Oracle
Permitting and Licensing (OPAL / "ATLcloud Permitting")** on **2026-12-22**.

- `CUTOVER_DATE: 2026-12-22` and `ACCELA_DEADLINE: 2026-12-19` in `config.yaml`.
  Assume Accela may freeze or go read-only a few days before the cutover.
- **The Accela archive becomes irreplaceable after the cutover.** Treat it like
  production data: checksums, a backup copy, and no destructive operations.
- Accela, open data and OPAL are separate sources behind one schema.

---

## Repo layout

```
/pipeline                Python package
  /sources               adapters: accela.py, opendata.py, opal.py
  archive_accela.py      Phase 0 scraper
  snapshot_opendata.py
  parse.py  merge.py  geocode.py  score.py  export.py
  config.yaml            weights, dates, contact email, paths, thresholds
  crosswalk.yaml         raw permit types → categories
  /reference             static inputs committed to git (CPI table, boundaries)
/tests                   pytest; HTML/JSON fixtures copied from the archive
/data                    gitignored: raw archives, parquet, duckdb
  /raw/accela            gzipped HTML + checkpoint.sqlite + MANIFEST.sha256
  /raw/opendata/YYYY-MM-DD/
/web                     Vite + TypeScript
  /public/data           static exports (committed, small)
/logs
/docs                    ARCHIVE_CHECK.md, METHODOLOGY.md, EMBED.md, VALIDATION.md
Makefile
```

**Tooling:** Python 3.12 via `uv`; Playwright (Chromium); DuckDB with the
spatial extension; `h3` v4; `pyarrow`; `usaddress`/`scourgify` for address
normalization; `pytest`. Frontend: Vite, TypeScript, MapLibre GL, deck.gl.

**Makefile targets:** `setup`, `recon`, `snapshot`, `archive TIER=n`,
`archive-status`, `backup`, `parse`, `merge`, `geocode`, `score`, `export`,
`test`, `dev`, `build`, `refresh`, `all`.

**Public repo by default:** code public, `/data` gitignored. `config.yaml`
reads my contact email from `.env` (gitignored), never hard-coded.

---

## Phase 0: Archive Accela and open data (start immediately)

**Goal:** get raw data onto disk before the cutover. No parsing in this phase.

### 0a. Recon (report, then wait for my go-ahead)
- Find which Accela host is live: `aca-prod.accela.com/ATLANTA_GA` and/or
  `aca3.accela.com/atlanta_ga`.
- Read `robots.txt` and the terms of use. Summarize what's reasonable.
- Confirm a **no-login** public search exists for Building records by date
  range. If search requires login, stop and tell me.
- Map the search mechanics: results per page, any cap per search, pagination
  (ASP.NET postbacks and VIEWSTATE), and whether results can be exported
  (some ACA sites offer a CSV download of search results; use it if present).
- Find the earliest record date available (Atlanta has used Accela since
  ~late 2009).
- Open about 5 detail pages for different record types. List the available
  fields: work description, address, **parcel ID**, record type, status
  history, dates, **dwelling units**, square footage, related/parent records
  (revisions, amendments, master permits), and **every value-type field**
  (declared job value, calculated/plan-review valuation, fees).
- **Valuation location check (critical for the value heatmap):** report
  whether valuation appears in (a) Accela search results / CSV export,
  (b) the open data dataset, (c) only on detail pages. Give coverage % by
  category and year for each. If valuation exists only on detail pages,
  propose a tier adjustment so value coverage for high-dollar categories is
  maximized before the deadline.
- Find the City of Atlanta permit dataset on its open data portal (Socrata or
  ArcGIS). Record the endpoint, schema, row count, date range, update cadence,
  and coordinate and valuation coverage.
- Report how many requests one **fully expanded** detail page costs (do the
  collapsible sections trigger postbacks?) and which tabs need separate
  requests. Use this in the estimate.
- Estimate total requests, disk size, and ETA per tier.

### 0b. Archive in priority order
Each tier must be useful on its own. Whatever has finished when the job stops
is usable.

1. **Open data full snapshot** → `data/raw/opendata/YYYY-MM-DD/` with the
   schema and a download timestamp.
2. **Accela search results**, all Building records, **every year available**
   (earliest record date → present), in weekly windows, working backward from
   the present. Shrink a window automatically if a search hits a result cap.
   If CSV export of results exists, prefer it. Search pages are cheap (many
   records per request), so full history here is the priority.
3. **Accela detail pages for high-signal types:** demolition, new
   construction, additions, major renovation or alteration, across all years.
   Newest first.
4. **Accela detail pages for all remaining non-trade types**, all years.
5. **Supplemental tabs** (Related Records, Processing Status, Fees,
   Inspections) for tier-3 records, newest first. Related Records comes first
   because it drives revision/master-permit dedupe for the value metrics.
6. **Trade permit detail pages** (electrical, plumbing, HVAC, mechanical).
7. **Supplemental tabs for everything else**, only if time remains.

In tiers 3, 4 and 6, every detail page is saved fully expanded (see scraper
rules).

If time runs short, the full search-result history (tier 2) is never traded
away. Detail-page coverage for older years is what gets narrowed.

### Scraper rules (non-negotiable)
- 1 request every 2–3 s with jitter, single concurrency, one browser context.
- User-Agent identifies the project and my contact email (from `.env`).
- Exponential backoff on errors. After 5 consecutive failures, pause 15 min;
  after 3 pauses, stop and log why.
- On a CAPTCHA, block page or login wall: **stop and alert me. Never bypass.**
- Resumable: `checkpoint.sqlite` tracks every window and record
  (pending / done / failed / empty) with timestamps and HTTP status.
- **Capture complete pages, not just what's visible on load.** Before saving
  a detail page, expand every collapsible section (e.g. "More Details",
  "Application Information", "Application Information Table" / custom
  fields, "Parcel Information", "Owner", "Additional Information"). If a
  section loads via postback/AJAX, wait for it. Verify expansion by checking
  for the section's field labels, and mark the record `incomplete` in the
  checkpoint if any section failed to expand.
- Tabs that need separate requests (Related Records, Fees, Inspections,
  Processing Status / workflow history) are saved as separate files and
  fetched in their own tier (below), so they never slow down the
  must-have tiers.
- Raw HTML stored gzipped:
  `data/raw/accela/{search|detail|related|fees|inspections|workflow}/{id}.html.gz`.
  The raw archive is the source of truth. Any field we didn't think to parse
  today can be parsed later without re-scraping.
- `MANIFEST.sha256` updated as files land.
- Session handling: detect expired sessions or VIEWSTATE errors, re-open the
  search, and resume the window.
- CLI: `--tier`, `--start`, `--end`, `--max-records`, `--resume`, `--dry-run`,
  `--status`.
- Designed to run for days in tmux/nohup. Logs to `logs/accela_archive.log`.
  Prints a progress summary every 1,000 records: per-tier counts, records/hour,
  ETA vs. `ACCELA_DEADLINE`, disk used.
- At startup and hourly, warn if tier 3 is projected to miss the deadline, and
  suggest a narrower date range.
- `make backup` rsyncs `data/raw/` to a path set in `.env`, such as an external
  drive or a synced cloud folder, and verifies checksums. Remind me to run it
  daily.

### 0c. Archive check
After the first ~100 detail pages, write `docs/ARCHIVE_CHECK.md` with field
presence rates, 3 example records, and any empty, login-walled or truncated
pages. Wait for my review before the long run.

### 0d. Final snapshot
On 2026-12-21: a second full open-data snapshot, plus one last tier-2 pass for
the most recent 30 days.

---

## Phase 1: Parse, normalize and merge

### Data model, built for extensibility

The principle: **extract everything, normalize what we use now, and keep the
rest queryable.** No field on the page is thrown away, and every normalized
value can be traced back to its raw source.

**1. `permit_attributes` (long table, lossless).** Every label/value pair from
every section and tab of every page:
`source, source_record_id, page (detail|related|fees|…), section,
field_label, field_value_raw, parser_version`.
The parser handles this generically (walk all label/value structures and
custom-field tables), so new or unfamiliar fields are captured
automatically. `logs/field_inventory.md` lists every distinct
`section.field_label` with fill rate and example values. This is the menu for
future features.

**2. `permits` (wide, normalized: one row per record).**
- Identity and provenance: `source, source_record_id, legacy_record_id,
  record_type_raw, record_subtype_raw, parser_version, scraped_at`
- Classification dimensions (each derived by rules in `crosswalk.yaml` from
  record type, custom fields and description; every one keeps an `unknown`
  value):
  - `category` (the scoring category: NEW_CONSTRUCTION, DEMOLITION,
    MAJOR_RENOVATION, ADDITION, TRADE, OTHER)
  - `work_class`: new, addition, alteration/renovation, repair, demolition,
    trade, site/land, sign, other
  - `occupancy_class`: residential, commercial, mixed-use, institutional,
    industrial, unknown
  - `use_type`: single-family, duplex/2–4 unit, multifamily 5+, ADU,
    townhome, office, retail, restaurant, hotel, warehouse, etc.
  - `construction_type` / IBC occupancy group, when present
  - `scope_tags[]`: keyword tags from the description (roof, kitchen, bath,
    foundation, pool, solar, fence, deck, HVAC replacement, fire repair,
    interior renovation, …), with the rules in config
- Values, all kept separately and never merged: `valuation_declared,
  valuation_calculated, fees_total`, each with a 2026-dollar twin, plus
  `valuation` (the default choice) and `valuation_source`
- Size and units: `dwelling_units, units_added, units_removed, sq_ft,
  stories, buildings`
- Dates: `applied, accepted, issued, first_inspection, finaled, expired`;
  derived `days_to_issue`, `days_to_final`
- Status: `status`, `status_history` (JSON)
- Location: `address_raw, address_norm, block_label, parcel_id, lat, lon,
  geocode_quality, h3_r9, h3_r8, h3_r7, neighborhood, npu, council_district,
  zip`
- Relationships: `parent_record_id, related_record_ids[], is_revision,
  is_master`
- People (internal only): `owner_name, applicant_name, contractor_name,
  contractor_license`. **Never exported or published.** They're kept for
  private analysis, e.g. "same owner across many parcels."
- Flags: `is_public_owner, suspect_value, incomplete_capture, flags[]`

**3. Related tables:** `inspections` (type, date, result), `fees`
(item, amount, date), `workflow` (task, status, date), `relationships`
(record ↔ record, relation type).

**4. `crosswalk.yaml` is the single place classification rules live.**
Changing a rule and re-running `make parse` reclassifies the whole history
offline. Each rule is tested.

### Rules
- **Adapters:** `accela.py` (offline from the archive only), `opendata.py`,
  `opal.py` (stub until OPAL launches; see Phase 6).
- **Category crosswalk** (`crosswalk.yaml`): `NEW_CONSTRUCTION, DEMOLITION,
  MAJOR_RENOVATION, ADDITION, TRADE, OTHER`. Also use keyword rules on the
  description for ambiguous types, such as "alteration" with high valuation.
  The build fails if any raw type is unmapped, and prints them.
- **Which permits count:** issued permits only. Exclude void, withdrawn,
  cancelled, never-issued and duplicate records. Keep the status for
  diagnostics. The event date for all time series is `issued_date`.
- **Address normalization:** standardize with `usaddress`/`scourgify`. Derive
  `block_label` as "700 block Brookline St SW" (house number floored to the
  hundred).
- **Geocoding:** use source coordinates first. Then the US Census batch
  geocoder (free, no key) for the rest, with results cached in
  `data/geocode_cache.parquet`. Records outside the City of Atlanta boundary
  are dropped from the map but logged.
- **Valuation rules:**
  - `valuation` = the calculated/plan-review value when present, else the
    declared value. Record which in `valuation_source`. Keep both raw fields.
  - Placeholders and errors: treat $0, $1 and other values below a
    configurable floor (default $100) as missing. Flag values above $500M and
    any value >50× the median for its category and year as
    `suspect_value`, and list them in `logs/value_review.md` for manual review.
    Never silently drop a value.
  - Revisions and amendments (`is_revision`) contribute only the **increase**
    over the parent's value, or $0 if no change. They never add the full value
    again.
  - Master/phased permits: if child permits' values sum to roughly the
    parent's, count the children only. Log every such decision.
  - Missing valuation is **not imputed** in the published value metrics.
    Coverage is reported instead (Phase 5).
- **Inflation:** convert valuation to 2026 dollars using annual CPI-U (BLS
  series CUUR0000SA0), stored as a static CSV in `/pipeline/reference`.
- **Public and institutional projects:** flag city, county, state, school,
  MARTA, airport and federal owners or applicants where detectable
  (`is_public_owner`). Include them in counts, but give them their own map
  filter, on by default.
- **Merge and dedupe:** join Accela and open data on record number, with
  Accela taking precedence for fields it has. Write match rates and conflicts
  to `logs/merge_report.md`.
- **Tests:** pytest fixtures from about 20 real archived pages covering every
  category, plus edge cases (missing valuation, multiple addresses, revisions).
  Parser changes must keep the tests green.

Output: `data/permits.parquet` and `data/permits.duckdb`.

---

## Phase 2: Scoring

- **Geography:** H3 resolution 8 (about 0.7 km²). Also export resolution 7 for
  zoomed-out views. Neighborhood and NPU aggregates come from official City of
  Atlanta boundary files committed to `/pipeline/reference`.
- **Time:** calendar quarters, covering **every year available**, COVID years
  included. Years with partial source coverage (e.g. early Accela years) stay
  in, flagged `partial_coverage` in the manifest and marked in the UI. Nothing
  is dropped for looking unusual.
- **COVID period:** `COVID_PERIOD: 2020Q2–2021Q4` in `config.yaml` (adjust
  once the data shows when activity actually dipped and recovered). These
  quarters stay in every metric and in the baseline. They are annotated, not
  removed or smoothed.
- **Weighted activity** per hex per quarter = Σ (category weight × value
  factor):
  - Weights in `config.yaml`: demolition 5, new construction 5, addition 2,
    major renovation 2, other 0.5, trade 0.2.
  - Value factor = 1 + log10(1 + valuation_2026usd / 10,000), capped at the
    99th percentile so one stadium doesn't dominate.
  - New residential construction adds +1 per dwelling unit, capped at +20.
- **Permit value metrics** (alongside weighted activity), per hex per
  quarter, overall and by category:
  - `value_sum`: total valuation in 2026 dollars, no cap (the real number).
  - `value_median`: median project value.
  - `value_coverage`: share of permits in that hex and quarter with a usable
    valuation.
  - `value_change`: trailing-4-quarter `value_sum` ÷ long-run quarterly mean,
    same baseline rules as the change score.
  - Hexes with value coverage below a configurable threshold (default 50%)
    are drawn with a hatched "low value coverage" pattern, not hidden.
  - Neighborhood/NPU aggregates also include value per acre, since those areas
    differ in size.
- **Baseline:** each hex's **long-run quarterly mean across all available
  years** before the trailing window, **COVID years included**. The baseline
  window is configurable (`BASELINE: all | YYYY–YYYY`) so I can compare
  alternatives later, but the published default is `all`.
- **Change score:** trailing-4-quarter weighted activity ÷ the hex's baseline
  quarterly mean.
- **COVID impact report:** in `VALIDATION.md`, show citywide and
  per-category activity through the COVID period, and how much the change
  scores of the top 20 hexes shift if COVID quarters were excluded from the
  baseline. This is reported for transparency only. The published numbers
  keep COVID in. Hexes below a minimum baseline (configurable, default 3
  weighted points per year) get a "new activity" label instead of a ratio. Also
  compute a z-score for diagnostics and the methodology page.
- **Teardown → rebuild:** a demolition followed by new construction on the same
  parcel (address fallback) within 36 months. Count these per hex and per
  quarter.
- **Migration discontinuity:** quarters within ±2 of `CUTOVER_DATE` are marked
  `transition`. In those quarters, normalize change scores by the citywide
  total so a citywide backlog dip doesn't read as local cooling. Also flag any
  quarter where citywide volume deviates >30% from the trailing year.
- **Sensitivity check:** recompute the top-20 hexes with all weights set to 1
  and with no value factor. Report the overlap in `VALIDATION.md`. If the
  rankings are fragile, say so.
- `docs/METHODOLOGY.md`: a plain-English explanation of every metric, the
  weights, the baseline and the limitations, written for blog readers.
  Include a section saying plainly that the data covers every available year
  unaltered, that 2020–2021 were affected by COVID-19 (with the citywide
  chart showing the effect), and that the migration quarters reflect a change
  of permit systems, not necessarily a change in construction. The map
  links to it.

---

## Phase 3: Static export

`pipeline/export.py` → `web/public/data/`:
- `manifest.json`: quarters, metrics, resolutions, data-through date, cutover
  date, source credits, build timestamp.
- `hex/r8/{quarter}.json`, `hex/r7/{quarter}.json`: columnar arrays
  (`h3[], count[], weighted[], change[], teardown[], value_sum[],
  value_median[], value_coverage[], value_change[]`, plus counts and
  value_sum by category).
- `detail/{h3_r6_parent}.json`: lazy-loaded hex detail (time series, permit
  mix, top 10 projects by value).
- `areas/neighborhoods.json`, `areas/npu.json`: simplified boundaries with
  per-area time series.
- **`permits_public.parquet`** (for custom views, lazy-loaded): one row per
  permit with every public-safe normalized dimension and value field.
  Location is `h3_r9` + `block_label` + `neighborhood`/`npu` only (no
  coordinates finer than H3 r9, no house numbers for residential, no
  people's names). Description trimmed and scrubbed as below. Sorted and
  row-grouped by `issued` quarter so the browser can fetch only the ranges it
  needs via HTTP range requests. Report its size.
- `views.yaml` → precomputed presets. Each named view is a filter + metric +
  value field, e.g.:
  ```yaml
  residential_reno_declared:
    label: "Residential renovations & additions (declared value)"
    filter: {occupancy_class: residential, work_class: {not: [new, demolition]}}
    metric: value_sum
    value_field: valuation_declared
  ```
  `make export` precomputes hex files for every view in `views.yaml`, so
  blog-featured views load instantly without the parquet.
- Budget: < 1.5 MB compressed initial load (presets only), < 3 MB after a
  typical session. The custom-view parquet loads only when a reader opens
  the custom builder. Report the real sizes.
- **Privacy:** the map shows aggregates only. Project lists show category,
  description (trimmed to 120 characters, with names, phone numbers and emails
  stripped), value, issue date, and `block_label`. Never full residential house
  numbers. Commercial and public projects may show the full address.
- Exports are deterministic (stable ordering) so git diffs stay meaningful.

---

## Phase 4: Explorer frontend (embeddable)

### Map and controls
- MapLibre GL + deck.gl `H3HexagonLayer`, OpenFreeMap basemap (no key), with
  attribution for the basemap and "Data: City of Atlanta".
- Metric toggle: **Permits**, **Permit value ($)**, **Weighted activity**,
  **Change vs. long-run average** (with a sub-toggle: activity or value).
- Permit value uses **quantile color bins on a log scale**, because a few
  megaprojects would otherwise wash out everything else. The legend shows
  dollar ranges ("$1M–$5M"), and the tooltip shows the exact total and
  coverage %.
- Color: a sequential single-hue ramp for count and weighted activity, and a
  diverging ramp centered on 1.0× for change. No red "danger" styling. The
  legend shows text values.
- Category filter chips, including the public/institutional toggle.
- **View picker:** the preset views from `views.yaml`.
- **Custom view builder** (collapsible "Build your own" panel): filters on
  every public dimension (work class, occupancy, use type, scope tags,
  category, value range, units, date range, neighborhood), plus a metric
  (count, value sum, value median, units added, teardown→rebuild, change vs.
  baseline) and a value field (declared / calculated / fees / default).
  Runs in the browser with **DuckDB-WASM** over `permits_public.parquet`,
  aggregating to H3 in SQL. The view state goes in the URL, so any custom view
  is a shareable link. In embed mode the builder can be hidden
  (`controls="minimal"`).
- Example the builder must support: *residential, excluding new
  construction, value = declared value, 2019–2026, change vs. long-run
  average.*
- Time slider by quarter with play/pause (about 0.8 s per step), spanning all
  available years. Annotated bands on the slider:
  - **COVID period:** a shaded band labeled "COVID-19". When the current
    quarter is inside it, a small note says "Activity in this period was
    affected by COVID-19."
  - **System migration:** transition quarters hatched, with a tooltip
    explaining the Accela → OPAL switch.
  - **Partial coverage:** early years with incomplete records are marked.
- Optional neighborhood/NPU outline overlay, and neighborhood search with
  fly-to.
- Resolution switches between r7 and r8 with zoom.

### Detail panel (click a hex or neighborhood)
- Sparkline of the selected metric over all quarters, with the COVID and
  migration periods shaded and the long-run average drawn as a reference line.
- Permit mix by category, teardown → rebuild count, and the top projects list.
- A "Data through ___" stamp and a link to the methodology.

### States
- Loading skeletons, a clear empty state ("No issued permits this quarter"),
  and an error state if the data fails to load, with a retry button.

### Shareable state
- URL hash: `#q=2024Q3&m=change&c=new,demo&z=13&lat=..&lng=..&sel=<h3>`.
- A "Copy link to this view" button.

### Embedding (static-site-generator friendly)
1. **Web component (primary):** a single ES module bundle exposing
   `<atl-permit-map>` with attributes `data-base-url`, `quarter`, `metric`,
   `height`, `theme` (`auto|light|dark`) and `controls` (`full|minimal`). It
   uses shadow DOM so blog CSS can't break it and it can't break the blog. It
   should work inside Markdown/MDX with one `<script type="module">` and one
   tag.
2. **iframe fallback:** `?embed=1` gives minimal chrome, an "Open full map ↗"
   link, and auto-height via `postMessage` (include a 10-line listener snippet).
3. **Standalone full page:** `/index.html`.
- Base path and data URL are configurable at build time and runtime. The app
  must work when served from a subpath such as `/projects/permits/`.

### Quality bar
- Mobile-first: works at 360 px; panels become a bottom sheet; touch pan and
  zoom don't hijack page scroll in embed mode (two-finger or tap-to-activate).
- Theme: `prefers-color-scheme` plus the `theme` attribute.
  `prefers-reduced-motion` disables autoplay and fly-to animation.
- Accessible: keyboard-operable controls, visible focus, ARIA labels, a
  screen-reader summary of the current view, and a "View as table" toggle
  listing the top 25 hexes/neighborhoods.
- Lighthouse ≥ 90 for performance and accessibility on the embed page. Test in
  Safari iOS, Chrome Android and desktop Chrome/Firefox/Safari.

---

## Phase 5: Validation and publishing

### `docs/VALIDATION.md`
- **Known-change check:** do the change score and teardown counts rise where
  and when expected? Check Adair Park, Westview, Reynoldstown, Grove Park,
  Pittsburgh, Old Fourth Ward and the Westside and Eastside Beltline
  corridors, and include small time-series charts for each.
- **Coverage:** records per year by source, geocode success rate, valuation
  coverage, and the share of records excluded and why.
- **Sensitivity:** the weight and value-factor robustness results from
  Phase 2.
- **COVID impact:** the COVID impact report from Phase 2.
- **Value coverage:** % of permits with usable valuation by year, category
  and source; how much value comes from the top 1% of permits; the
  `suspect_value` review list and how each was resolved; and the revision and
  master-permit dedupe counts.
- **Migration:** citywide volume before and after the cutover.
- **Extraction completeness:** the field inventory (every distinct field and
  its fill rate), % of detail pages fully expanded, the classification
  `unknown` rates for each dimension, and spot checks of 25 random records
  comparing parsed fields against the raw page.
- **Builder parity:** for 5 preset views, confirm that the DuckDB-WASM custom
  result matches the precomputed export exactly.
- **Known-record test:** permit `BB-202601042` exists in the Accela archive
  and, after the migration, matches its OPAL record.

### Publishing
- `make build` → `web/dist/`, fully static.
- `docs/EMBED.md`, with two deployment options:
  - **A (simplest):** copy `web/dist` into the blog's static/public folder
    under `/projects/atl-permits/`, then embed with the web component.
  - **B:** deploy `web/dist` to a free static host on a subdomain (such as
    `maps.charliefaber.com` on Cloudflare Pages or Netlify) and embed
    cross-origin. Include CORS and caching headers.
  - Snippets for plain Markdown, MDX, and a raw HTML include.
- Cache headers: data files hashed or versioned via `manifest.json`;
  `manifest.json` itself short-cache.

---

## Phase 6: After the cutover (OPAL), and ongoing refresh

- After 2026-12-22, inspect the OPAL public portal: public search, JSON
  endpoints behind the UI, official export or API, record ID format, and
  whether legacy Accela numbers are preserved. **Report before implementing.**
  Prefer an official export or API. Otherwise use the same scraper rules.
- Check whether the open-data permit dataset keeps updating after the cutover.
  If it freezes, note the last update date in the manifest.
- Implement `sources/opal.py` and extend `crosswalk.yaml` for OPAL record
  types.
- `make refresh` (run locally, monthly) pulls new OPAL and open data records,
  re-parses, re-scores, re-exports, runs the tests, and commits
  `web/public/data`.
- CI (GitHub Actions) runs **tests and the static build/deploy only. It never
  scrapes anything.**
- The UI shows the "Data through" date prominently so stale data is obvious.

---

## Out of scope for v1 (candidates for v2)
Census/ACS demographic overlays, Fulton County sales and assessments, Beltline
and MARTA overlays, a guided story mode, neighborhood report pages, and
coverage of jurisdictions outside the city (DeKalb, Decatur, East Point, etc.).
