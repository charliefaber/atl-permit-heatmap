# Phase 0a recon (Accela and open data)

Checked 2026-12-15 against spec v2. Raw probes ran single-threaded at 2–3 s per request.

## Accela Citizen Access

- **Live host:** `https://aca-prod.accela.com/ATLANTA_GA`. `aca3.accela.com/atlanta_ga` redirects
  there (301). Cloudflare bot management sits in front; one request from headless Chromium's
  default user agent got a Cloudflare block page, so the archiver runs a visible browser.
- **robots.txt / terms:** no robots.txt on either host (404). The portal links no terms of use.
  Accela's corporate site terms grant a limited licence for informational, non-commercial use.
- **Operations pause:** a site banner says permitting is paused Dec 10–21 for the OPAL move.
- **Search (no login):** `Cap/CapHome.aspx?module=Building&TabName=Building`, filtered by date
  range. 10 rows per page with async paging. The count only says "100+". **"Download results"**
  exports every row of the search as CSV (a 6-month window exported 22,283 rows; no cap seen).
  CSV columns: Date, Record Number, Record Type, Address, Description, Permit Name, Status,
  Short Notes.
- **Earliest record:** 1999-12-21. Records before about late 2009 are converted legacy data,
  all typed `Building/Historical/NA/NA`.

## Detail pages

### Fields

Modern records have record type and status, work location, project description, owner,
licensed professional, parcel number, "Cost of Construction" (declared), "Valuation Calculator
Value" (calculated, sometimes), application square footage, housing units / total units, scope
code, IBC occupancy and construction type, fees (paid and unpaid), processing status (full
workflow history, which is where the issue date comes from), inspections, and Related Records
(parent, child and sibling permits, e.g. 32 related records for one townhome building).

Legacy records have owner, contractor, description, parcel and KIVA quantity tables (plans,
occupants, parking, sometimes dwelling units gained and, rarely, a building valuation).

### Request cost of a fully expanded page

| Part | How it loads | Extra requests |
|---|---|---|
| Open the record | search page, search submit, detail page | 3 page loads |
| More Details, Additional Information, Application Information (custom fields), Parcel | already in the HTML, hidden; expanding is client-side | 0 |
| Related Records (`GetBuildCapTree`), Processing Status (`GetProcessingData`), Fees (`DisplayFeePaid`, `DisplayFeeNoPaid`) | AJAX calls the page makes itself on load, done 2–4 s after the page | 0 by us (4 by the browser) |
| Inspections, first page (5 per page) | in the HTML | 0 |
| Inspections, pages 2..n | one UpdatePanel postback per page | 1 per page |

Measured: **9.7 s per fully captured page (about 370/hour)** including the AJAX wait.

## Valuation location check

Usable = value of $100 or more. "High-signal" = new construction, demolition, addition,
alteration, conversion.

**(a) Search results / CSV export:** no value column. 0% for every category and year.

**(b) Open data** (`JOB_VALUE`, which equals the declared "Cost of Construction": it matched on
all 5 records found in both sources):

| Layer | Years | High-signal | Other non-trade | Trade |
|---|---|---|---|---|
| `Building_Permits_2009_2014` (BB- permits only) | 2009–2014 | 98–99% | 78–99% | n/a |
| `building_permit_featureLayer` (live, frozen since 2026-11-19) | 2022-09 → 2026-11 | 98–100% | 15–51% | 0% |
| none | 1999–2009, **2015-01 → 2022-09**, after 2026-11-19 | – | – | – |

**(c) Detail pages** (sample of 54 records across 7 years):

| Year | High-signal: declared / calculated | Other non-trade: declared | Trade: declared | Fees paid |
|---|---|---|---|---|
| 2001 | 0/4 / 0/4 | 0/2 | – | 0/6 |
| 2003 | 0/4 / 0/4 (legacy valuation 1/2 other) | 0/2 | – | 0/6 |
| 2008 | 0/4 / 0/4 | 0/2 | – | 3/6 |
| 2010 | 5/5 / 2/5 | 1/3 | 0/1 | 7/9 |
| 2015 | 5/5 / 1/5 | 1/3 | 0/1 | 7/9 |
| 2020 | 5/5 / 0/5 | 1/3 | 0/1 | 6/9 |
| 2025 | 5/5 / 0/5 | 2/3 | 0/1 | 8/9 |

The 44 Dec-2026 tier-3 pages: declared value 44/44, calculated value 0/44.

### What this means

- Valuation is effectively the **declared** value. The calculated value is rare after 2010.
- **Legacy years (1999–2009) have almost no valuation anywhere.** Value metrics for those years
  will have very low coverage whatever we scrape.
- For **2015-01 → 2022-09** the only source of valuation is the Accela detail page, and that
  source disappears at the cutover. Open data already covers 2009–2014 and 2022-09 → 2026-11.

### Proposed tier adjustment (not enabled; needs approval)

About 52,000 tier-3 records fall in 2015-01 → 2022-09; about 60% are new construction or
commercial/multifamily work. At 370 pages/hour, about 34,000 tier-3 pages fit before
2026-12-19 after tier 2. In spec order (newest first) those hours go to 2023–2026, where open
data already has the value. Proposal: fetch tier 3 in this order (newest first within each band):

1. Records after the open-data freeze (2026-11-20 on): a few hundred.
2. 2015-01-01 → 2022-09-19, new construction and commercial/multifamily types (~30,000).
3. 2015-01-01 → 2022-09-19, everything else in tier 3 (~22,000).
4. Everything else in tier 3, newest first.

Cost: fewer detail pages for 2023–2026, so fewer units, square footage and workflow (issue)
dates there; open data still gives counts, status dates and declared value for those years.
To enable it, uncomment `tier3_priority` in `pipeline/config.yaml`.

## Open data

- Endpoint: `https://services5.arcgis.com/5RxyIIJ9boPdptdo/arcgis/rest/services/building_permit_featureLayer/FeatureServer/0`
  (City of Atlanta org; feeds the Building Permit Tracker on gis.atlantaga.gov).
- 39,135 rows, opened 2022-09-20 → 2026-11-19, last edit 2026-11-19 (reportedly nightly
  before that; it now appears frozen). Coordinates 100%, parcel 98%, `JOB_VALUE` > 0 57%.
- Fields: RecordID, Name, OrigOpened, Opend, TypeCombo, Use_, Subtype, Group_, Address,
  Status_1, StatusDate, R_StatDate, JOB_VALUE, PARCEL, QUADRANT, JobValue, ACA_Link,
  StreetView, statusP. No issued-date field and no contractor/applicant names.
- Historical layer `Building_Permits_2009_2014/FeatureServer/2`: 21,545 BB- permits.
