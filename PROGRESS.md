# Progress

New sessions: read SPEC.md, then this file.

## Done
- **0a Recon** (2026-12-15). Live host `aca-prod.accela.com/ATLANTA_GA` (`aca3` 301-redirects there),
  behind Cloudflare bot management. No robots.txt, no terms link on the portal. A no-login Building
  search by date exists, with a "Download results" CSV export. Records start 1999-12-21.
  Open data: ArcGIS `building_permit_featureLayer` (city org `5RxyIIJ9boPdptdo`).
- **0b Tier 1** (2026-12-15): open-data snapshot in `data/raw/opendata/2026-12-15/`:
  live layer 39,135 rows (opened 2022-09-20 → 2026-11-19) and the 2009–2014 historical layer
  21,545 rows. Row counts were verified against each layer's own count.
- **0b archiver** `pipeline/archive_accela.py` built (20+ unit tests in `tests/`). Trial runs
  2026-12-15: tier 2, 3 windows (707 rows, about 8 s per window); tier 3, 44 detail pages saved
  (about 9-10 s per page, ~80 KB gzipped each) plus 33 `26TMP-` records not found. No blocks.
- **0c** `docs/ARCHIVE_CHECK.md` written from those 44 pages.
- **Spec v2 rework** (2026-12-15, late): extra 0a items done and written up in `docs/RECON.md`
  (value-type fields, valuation location check with coverage by year and category, request
  cost of a fully expanded page). Archiver updated to the v2 tiers (5 and 7 supplemental,
  6 trade) and full-page capture. The 44 tier-3 pages were recaptured fully expanded with
  their AJAX sections; tier 5 trial saved 2 extra inspection pages for 1 record.
  `docs/ARCHIVE_CHECK.md` regenerated. **Waiting for review.**
- **Phase 1** (2026-12-16, on the archive as it stood: tier-2 windows back to ~2017, 44 detail
  pages, open-data snapshot 2026-12-15). `pipeline/sources/accela.py` + `opendata.py` (archive
  only, no requests), `crosswalk.yaml` + `classify.py`, `parse.py`, `geocode.py`, `merge.py`.
  Outputs `data/permits.parquet` / `.duckdb` (560K records, 342K counted), `logs/field_inventory.md`,
  `logs/merge_report.md`, `logs/value_review.md`. Reference files (city limits, council
  districts, neighborhoods, NPU, ZIP from the city's DPCD map service; BLS CPI-U) in
  `pipeline/reference/` via `pipeline/fetch_reference.py`. 22 redacted fixtures in
  `tests/fixtures/accela/`. Census geocoding: 57K addresses sent, ~91% of looked-up permits matched, cached.
- **Phase 2** (2026-12-16). `pipeline/score.py` -> `data/scores/` (hex r8/r7, neighborhood, NPU,
  citywide by quarter; `quarters.json` flags), `docs/VALIDATION.md`, `docs/METHODOLOGY.md`.
  354 tests pass. Rerun everything with `parse`, `merge`, `score` as the archive grows.
- **Archiver priorities** (2026-12-16, approved): tier-3 priority bands on (newest first, then
  2024-10..2025-09 to fill the open-data hole, then 2015..2022-09 new/commercial/multifamily,
  then the rest of 2015..2022-09); `26TMP-` records skipped; tier 4 cut to construction-related
  types (`tier4_skip_non_permit`). Dry run: tier 3 56,068 left, tier 4 28,250 left (was 240,338).
  The running archiver picks this up only after a restart (`--resume`).
- **Phase 3** (2026-12-16). `pipeline/privacy.py` (description scrubbing, public location),
  `pipeline/views.yaml` (6 presets), `pipeline/export.py` -> `web/public/data/`;
  `logs/export_report.md` has the sizes. Initial data load 19 KB gzip; detail files 1.3 MB gzip
  total (23 files, up to ~180 KB each, loaded on click); `permits_public.parquet` 9.1 MB
  (one row group per quarter, loaded only by the builder). Output is byte-identical across runs.
- **Phase 4** (2026-12-16). `web/`: Vite + TypeScript web component `<atl-permit-map>` (MapLibre 6
  + deck.gl 9 H3 layers, OpenFreeMap basemap, DuckDB-WASM builder self-hosted in `public/duckdb/`).
  `make dev` -> http://localhost:5173/; `make docker` -> nginx at http://localhost:8080/;
  `make web-build` -> `web/dist/` (site) and `web/dist/lib/` (component). Embedding: `docs/EMBED.md`.
  Bundle: main JS 674 KB gzip + MapLibre worker ~150 KB gzip; first view ~0.85 MB gzip in all.
  Checked in headless Chromium: desktop, 360 px, dark embed, the spec's builder example.
  Not done yet: Lighthouse run, Safari/iOS/Android/Firefox testing, hatch-pattern check (see Open questions).
- **Explorer rework: data cubes + native MapLibre** (2026-12-16). Export writes one sparse binary
  cube per geography (`pipeline/cube.py`, `web/src/cube.ts`) instead of one JSON file per
  month/quarter/view: 6,222 data files -> 440, and the browser computes every time window,
  category subset, color step and change score locally (a frame draws in ~0.7 ms; scrubbing and
  play make no requests). deck.gl and h3-js removed: hexes are native MapLibre layers painted by
  feature-state, under the basemap labels. Main bundle 672 -> 345 KB gzip; embeddable
  `lib/atl-permit-map.js` ~1 MB -> 371 KB gzip (MapLibre worker now a sibling file). New: 1/3/12-month
  windows (default 12), neighborhood/NPU choropleths (per 100 acres), teardown and housing-unit
  metrics, change for category subsets, a citywide chart of the metric in the timeline, and a
  "What stands out" panel. Browser change scores match `score.series_metrics` exactly (tested on
  the same series) and the published tables on 16,666 of 16,666 r8 hex-quarters. Initial data
  load 279 KB gzip (manifest + r8 cube = every month). 373 tests pass.
- **Tier 2 complete** (2026-12-16): 1,413 search windows, 1,405,800 search rows back to 1999-12
  (one window failed: 2017-10-25, download timeout). Rebuilt parse -> merge -> score -> export:
  1,409,861 records, 912,506 counted, 834,352 scored in the city across 1999Q4..2026Q4; partial
  quarters 34 -> 3. Crosswalk gained Tree Complaint, Sign General Advertising, Sign
  Non-Conforming, Subdivision Quality Control Review, Airport Concessions and the legacy
  prefixes BCOC- (certificates of occupancy) and ##CAP- (building complaints). r8 cube
  125 -> 561 KB.
- **Public build and new map style** (2026-12-16): grid cells are drawn as a heatmap gradient
  when zoomed out (zoom < 12) that cross-fades into circles sized by value (area-proportional)
  when zoomed in; change scores are circles at every zoom. Thin value coverage is a hollow ring
  instead of hatching. Descriptions are no longer exported anywhere. `make site` builds
  `web/dist-public/` (no builder, no DuckDB, no permit parquet; 12.8 MB) for GitHub Pages;
  tested embedded by iframe in a mock blog at a subpath.
- **Pared-down explorer** (2026-12-16): three metrics (Permits, Value, Change), six permit
  types, Grid or Neighborhood, a fixed 12-month window, search, "What stands out", copy link
  and table. Removed: weighted / teardown / housing-unit metrics (units had no data: they come
  only from detail pages), value change, preset views, NPU, per-acre toggle, outline picker,
  layer toggles, 1/3-month windows and the custom builder with DuckDB-WASM (site 101 -> 14.6
  MB). Old links fall back to the nearest view. `docs/GUIDE.md` is the reader's guide.
- **2009 fix** (2026-12-16): 11K records converted from the previous system (Apr 2009-2010)
  have a blank status and were dropped as not issued, so mid-2009 showed ~100 permits a month.
  `crosswalk.blank_status_ambiguous_before: 2011-01-01` counts them as ambiguous; 2009 now
  19,716 permits (was 9,552), 844,664 scored.

## Next
0. Rerun `parse` -> `merge` -> `score` whenever the archive has grown (each is offline except
   Census lookups of new addresses). The build stops on any record type missing from
   `crosswalk.yaml`: add it and rerun (tier 2 keeps reaching older types).
1. Tier 3 in `tier3_priority` band order: `--tier 2,3 --resume` (also retries 2017-10-25).
   At ~330 pages/h about 27K of 148K pending pages fit before 2026-12-19: bands 0-1 in full and
   about 22K of the 32K band-2 records (newest first). Ignore the projection's `--start`
   suggestion: it filters by date only and would skip the bands.
2. Set `BACKUP_DIR` in `.env` and run `.venv\Scripts\python.exe -m pipeline.backup` daily
   (approved 2026-12-16; waiting for the backup path).
3. 0d on 2026-12-21: second open-data snapshot, plus a tier-2 pass over the last 30 days. Windows
   already marked done are not re-fetched, so that pass needs a re-search option (not built yet).

## Open questions
- **Open data has a hole: no records opened 2024-10 to 2025-08** in the live layer (it jumps from
  2024Q3 to 2025-09). Values for that year can only come from detail pages (now tier-3 band 2).
- **Map reflects archive coverage.** Quarters whose tier-2 windows are not done show no permits
  (e.g. 2016Q2), and permit values exist for ~9% of permits, mostly recent detail pages, so value
  maps and value-change views lean high in recent quarters. Both improve as the archive fills.
- ~~Low-value-coverage hatch~~: resolved 2026-12-16; the native MapLibre `fill-pattern` draws real stripes.
- **Event dates are mostly not issue dates yet.** 91% of counted permits use the search-export
  date because their detail page (workflow "Issued" mark) is not archived; open data gives the
  issue date only while a record's status is still "Issued". Flag `event_date_not_issue_date`;
  share reported in `logs/merge_report.md` and `docs/VALIDATION.md`.
- **Is "Closed" always issued?** Mapped as issued (it is the normal end state of a permit).
  Detail pages will show which closed records never had an "Issued" mark.
- **Legacy BL\* records** (KIVA plan-review applications, e.g. BLR1-) are treated as not
  permits because each issued BB- permit lists its BL\* application as parent. Confirm when
  legacy pages are archived.
- ~~Airport~~: decided 2026-12-16, see Decisions.
- **Value metrics are thin**: 9% of scored permits have a usable value today (open data only).
- **Tier-3 order (proposal in `docs/RECON.md`).** Valuation exists only on detail pages for
  2015-01 → 2022-09. Fetch those years first (high-dollar types first), or keep the spec's newest
  first? Switch: `tier3_priority` in `pipeline/config.yaml` (off).
- **Legacy years have almost no valuation** in any source (0 of 12 high-signal 2001-2008 pages).
  Value metrics before 2009 will be very low coverage.
- **What the search "Date" column means.** BB-202610719 is dated 2026-12-10 in the export, but its
  workflow says it was issued 2021-11-23. So the date that tier-2 windows use is not always the
  opened date (maybe last activity or a re-filing). If it is last-activity, records can move
  between windows during a multi-day run. That risk is low while Accela is paused (Dec 10-21).
- **`26TMP-` records** (unsubmitted temporary applications) appear in search results but can't
  be opened through public search. 33 of the first 77 tier-3 records were these. Proposal: keep
  them in the tier-2 CSVs but skip them for detail pages.
- **0c sample is narrow:** all 44 pages are Dec 2026 records, mostly not issued yet, with no
  legacy pages. A second check after the long run starts would cover issued and pre-2010 records.
- **Valuation:** spec v2 says use the calculated value when present, else declared. Note that
  the calculated value is rare (2/5 high-signal in 2010, 0/49 sampled since 2020), and open data's
  `JOB_VALUE` is the declared value, so in practice `valuation` will almost always be declared.
- **Issue date:** there is no labeled field. Modern pages have "Marked as Issued on <date>" in the
  workflow; legacy pages don't. The open data `StatusDate` covers only 2022 onward.
- **Tier 4 scope:** it is mostly arborist, license, complaint and records-request types. Cut it
  to construction-related types?
- The open-data layer stopped updating on 2026-11-19 (it was reportedly nightly before).

## Decisions
- **2026-12-16. One build, no builder** (supersedes the separate public build): the custom
  view builder and DuckDB-WASM are removed; `permits_public.parquet` is still exported for
  local analysis but not shipped (`web/scripts/prune-public.mjs`). Spec deviation.
- **2026-12-16. Fixed 12-month window and three metrics** for ease of use; weighted activity
  remains the basis of the change score, and teardowns appear in the detail panel.
- **2026-12-16. Permit descriptions are not published** (SPEC Phase 3 allowed scrubbed ones).
  Legacy descriptions run names and phone numbers into other text (a contractor's name, then a
  phone number glued to a preceding digit), which the scrubber missed in 867 public rows. `description` is now in
  `export.PRIVATE`; detail panels show date, category, value and block only.
- **2026-12-16. Hexagon fills replaced by a gradient (zoomed out) and circles (zoomed in)**, at
  the owner's request. Same H3 aggregates and color breaks; areas stay choropleths.
- **2026-12-16. Public site has no custom-view builder** (`make site`, `VITE_LEAN=1`): keeps the
  site small and keeps permit-level rows off the public host. The full build still has it.
- **2026-12-16. Data cubes replace per-period files (spec Phase 3 deviation).** The spec's
  `hex/r8/{quarter}.json`, `views/...` and per-hex series in `detail/` are replaced by
  `cube/{geo}.{hash}.bin` (r7, r8, r9, neighborhood, npu: counts, weighted points, value,
  value coverage, teardowns, units, the official Phase 2 change per quarter, hexagon outlines),
  `cube/{geo}-cat.{hash}.bin` (the same by category, loaded on demand) and
  `cube/view-{view}-{geo}.{hash}.bin` per preset. Why: every slider step was a request, and only
  precomputed combinations could be shown. Files are content-hashed for immutable caching (spec
  Phase 5 cache headers); `detail/` now holds top projects only. Format in `pipeline/cube.py`.
- **2026-12-16. Time windows.** The slider still steps by month; the map sums the 1, 3 or 12 months
  ending there (default 12: single-month r9 cells are mostly 1-2 permits). Color steps are pooled
  per window length over fully covered months, computed in the browser. Change uses the latest
  complete quarter (`as_of_quarter`), never the quarter in progress.
- **2026-12-16. Change computed in the browser** for category subsets, preset views and custom
  views (same rules as `series_metrics`). One difference, matching the published tables: a
  trailing year with no activity is "no activity" (not drawn) rather than 0x. Browser-computed
  scores are not transition-normalized; the legend says "computed in your browser".
- **2026-12-16. `value_median` is not allowed in `views.yaml`.** A median over a window of months
  needs the raw values; the custom builder computes window medians with DuckDB instead.
- **2026-12-16. Area choropleths default to per 100 acres** (unequal areas), with a toggle for raw
  totals; hexagons are equal-area and stay raw.
- **2026-12-16. "What stands out" rankings** are neighborhood-level and descriptive; increase and
  decrease lists require the earlier total to be at least the median of all neighborhoods.
- **2026-12-16. Airport stays off the map.** Permits outside the city-limits polygon (most of
  Hartsfield-Jackson) stay in `permits` but not on the map, per the spec's boundary rule.
- **2026-12-16. Exports are gitignored for now.** `web/public/data/` is rebuilt by `make export`
  and changes with every archive run; commit it at publishing (Phase 5).
- **2026-12-16. Description privacy is heuristic.** Only ~44 records have owner/contractor names
  (detail pages), so `privacy.py` also strips "X residence/house", leading "Name -" segments,
  "Mr./Mrs./Dr. Name" and residential house numbers (floored to the hundred). Spot checks of
  the exports found no owner names; recheck after tier 3 adds detail pages.
- **2026-12-16. Palettes.** Diverging (change) is orange <-> gray <-> blue (no red). Sequential
  (counts, value, weighted) is 7-step viridis at the user's request (2026-12-16), replacing the spec's
  single-hue blue: yellow = low on the light map, purple = low on the dark map.
- **2026-12-16. Smaller hexes and pooled bins** (after review: counts saturated, values looked flat).
  Added H3 r9 (~0.1 km²) to scoring and export; the map shows r7 below zoom 10, r8 to zoom 12,
  r9 above, default zoom 11 (r8). Color bins are 7 quantile steps pooled over every fully
  covered quarter (`manifest.json` "bins"), so each color covers a similar share of cells and
  means the same in every quarter; only category subsets fall back to the quarter on screen.
  r9 detail files are grouped by r7 parent to keep clicks small.
- **2026-12-16. Log-spaced color steps** (user request: more color variety). Plain quantiles over
  every area and window spent most steps on quiet cells (1–5 permits) and put nearly every busy
  cell in the top step. Steps are now log-spaced from the median to the 98th percentile (still
  pooled over all windows). The zoomed-out gradient uses linear weights and reaches the top color
  at 70% density, so its whole palette appears.
- **2026-12-16. Overlays: BeltLine and MARTA** (user request). City DPCD transportation layers
  (`pipeline/fetch_reference.py --only transit`) -> `areas/transit.json` (38 KB). Drawn in neutral
  ink with a casing, not MARTA's line colors, so they stay legible over the multi-hue hexes;
  BeltLine in pink (solid = completed, dashed = planned). Toggles under "Show", in the URL as `ly`.
- **2026-12-16. Monthly time steps and intro animation** (user request). The slider steps by
  month (`hex_m/`, `views/*/m/`, monthly pooled bins). Change vs. long-run average stays a
  trailing-12-month score published per quarter; on a monthly slider each month shows its
  quarter's score. On load the map plays monthly counts from the first year to the latest full
  month (`as_of_month`) from one 63 KB file (`intro_r8.json`), ~9 s; skipped for links with a
  date, `intro="off"`, reduced motion, or any click/drag/key. Sparklines and detail facts stay quarterly.
- **2026-12-15. Spec v2 tiers.** Detail tiers are 3 (high-signal), 4 (other non-trade), 6 (trade);
  supplemental tiers are 5 (for tier-3 records) and 7 (for tiers 4 and 6). Existing checkpoint rows
  were migrated from tier 5 to tier 6 for trade.
- **2026-12-15. What "supplemental tabs" means here.** Related Records, Processing Status and
  Fees are loaded by AJAX calls the detail page makes itself, so they come with the detail page
  at no extra request; the archiver waits for them, and saves their raw responses as
  `related/`, `workflow/` and `fees/{id}.{method}.json.gz` (JSON, not HTML, because that is what
  the server sends). The only content that needs separate requests is inspection lists beyond
  the first page, so tiers 5/7 fetch those (`inspections/{id}.{grid}.p{n}.html.gz`, the raw
  postback responses). Per-inspection detail pop-ups are not fetched.
- **2026-12-15. Full-page capture.** The four collapsible sections (More Details, Additional
  Information, Application Information, Parcel Information) are hidden HTML; the archiver opens
  them all, then checks each is visible and shows field labels. A page also counts as
  `incomplete` if an AJAX section the page declares never loads. `--resume` retries incomplete pages.
- **2026-12-15. 44 pages verified offline.** The first v2 recapture flagged all 44 pages
  "More Details did not expand" because the check ran before the nested sections were open. The
  saved HTML showed every section expanded, so they were marked done (note in checkpoint); the
  check was fixed and re-tested live on three records.
- **2026-12-15. Tier 2 stores the portal's CSV export, not results-page HTML.** Spec 0b allows
  this. The export has every row of the search, while the HTML grid shows 10 per page. Files:
  `data/raw/accela/search/{start}_{end}.csv.gz`.
- **2026-12-15. Fresh ASP.NET session per search window** (cookies cleared in the one browser
  context). Recon showed exports otherwise include rows from earlier searches. Every export is
  checked: any row dated outside its window fails the window.
- **2026-12-15. Dates are set directly and checked before submitting.** The date widget can
  reset a typed start date to a default (seen: 12/15/2021).
- **2026-12-15. Headed Chromium, real browser UA plus a project tag and contact email.** Headless
  Chromium's UA ("HeadlessChrome") got a Cloudflare block page during recon. Rewriting it to look
  like a normal browser would be evasion, so the archiver runs a visible window instead.
- **2026-12-15. Windows sit on a fixed Sunday–Saturday grid** so reruns on later days reuse the
  same keys. Failed windows are split in half (down to one day), which also covers a result cap
  if one ever appears (none seen; one export returned 22,283 rows).
- **2026-12-15. Detail pages are opened through the search form by record number** (about 3
  requests per record). Direct `CapDetail` / `GlobalSearchResults` links need internal IDs, or
  were what got blocked during recon.
- **2026-12-15. Detail tiers (tier numbers updated for spec v2):** modern types are matched by regex on the record type; legacy
  (pre-2010) records are all typed "Historical", so they use the number prefix (BB- building;
  BE/BP/BH/BM trade → tier 6) plus keywords in the description for BB- records. Rules are in
  `pipeline/config.yaml`.
- **2026-12-15. `--max-records`** counts saved rows in tier 2 (stopping after the window that
  crosses the limit) and saved pages in tiers 3–5. **`--resume`** also retries failed items;
  pending items always resume.
- **2026-12-15. `make backup` is implemented in Python** (`pipeline/backup.py`). This machine has
  no rsync or make; run the commands in the Makefile directly.
- **2026-12-15. Open-data snapshot also stores `Building_Permits_2009_2014`** (BB- permits only,
  static since 2024) because it costs about 11 requests.
- **2026-12-15. `docs/ARCHIVE_CHECK.md` is public**, so its example records leave out names and
  show block-level addresses.
- **2026-12-15. Run the pipeline with `.venv\Scripts\python.exe`, not `python -m uv`.** In a new
  PowerShell window `python` resolves to Anaconda (no uv installed), so the first long-run launch
  failed with "No module named uv" before doing anything.
- **2026-12-16. Phase 1 deviations and choices.**
  - `permit_attributes` has an extra `item` column (row number within a section) so repeated
    rows (fees, KIVA quantity tables, related records) stay lossless.
  - Processing Status and Inspections are stored only in their structured tables
    (`workflow`, `inspections`, comments included), not as attribute rows: their free text
    would flood the field inventory.
  - `kind` dimension added: building / trade / site / sign are scored; `non_permit`
    (licenses, complaints, tree permits, records requests, QCR plan reviews, BLD-ONLINE
    pre-applications, 25TMP-/26TMP- temporary numbers) is kept but never scored.
  - Unmapped *statuses* do not fail the build (there are hundreds across non-permit types);
    they count as not issued unless an issue date exists, and are listed in the merge report.
    Unmapped *types* fail the build, per spec.
  - Event date = issue date when archived (workflow, or open-data status date while "Issued"),
    else the search-export date, else open-data opened date; flagged.
  - Suspect values stay in `permits` but are left out of value metrics until reviewed
    (`merge.suspect_values_in_metrics: false`).
  - A revision whose parent value is unknown adds $0 (flag `revision_parent_value_unknown`).
  - Fee rows: the fee grid is paged and only page 1 is archived, so `fees_total` uses the page's
    "Total paid fees" line; `fee_rows_complete` says whether the rows add up.
  - Geocoding: only counted permits are sent to the Census geocoder; the cache key is the
    normalized address. Point-in-polygon with DuckDB spatial.
  - Test fixtures: the archive had only Dec-2026 pages, so 17 of the 22 fixtures come from the
    Phase 0a recon sample pages (real pages, same site). All are redacted by
    `tests/fixtures/redact.py`, which verifies that no collected name survives and that
    all non-people fields parse identically to the original.
- **2026-12-16. Phase 2 deviations and choices.**
  - Change = trailing-4-quarter *mean* / baseline quarterly mean (so 1.0 = usual).
  - Baselines skip quarters with partial tier-2 coverage (`score.baseline_skip_partial`):
    un-archived weeks read as zero activity. They stay in every table, flagged.
  - Permits without a usable value get their category's median value factor in the weighted
    index (`score.missing_value_factor`). Without it, the open-data value gap (2024-10..2025-08)
    showed up as a fake 45% citywide drop. Value metrics never impute.
  - Transition-quarter normalization writes `change_adj` (= change / citywide change).
  - "As of" quarter = the last complete quarter (2026Q3 today).
