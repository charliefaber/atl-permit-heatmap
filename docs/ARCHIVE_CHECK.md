# Archive check (Phase 0c)

Generated 2026-12-15 23:37 from `data/raw/accela/checkpoint.sqlite`.

## Scope

- Search windows: {'done': 3, 'empty': 1, 'pending': 1410, 'split': 2} (707 result rows saved as CSV exports).
- Detail pages checked: **44** (modern: 44).
- Detail statuses (tiers 3/4/6): {'done': 44, 'empty': 33, 'pending': 630}. **Fully expanded: 44/44**; `incomplete` pages are listed at the end.
- AJAX sections saved as separate raw files: GetBuildCapTree 44/44, GetProcessingData 44/44, DisplayFeePaid 44/44, DisplayFeeNoPaid 44/44.
- Related Records: 8 pages list related records; 36 got an empty server response (no related records).
- Supplemental tiers 5/7 (inspection pages beyond the first): {'done': 1, 'none': 43}.
- Detail pages not saved: 33 (failed or not found).
- Opened dates covered: 2026-12-06 to 2026-12-10.
- Valuation coverage across years and categories (a 54-page sample, 2001-2025) is in `docs/RECON.md`.

## Field presence

Share of saved detail pages where each field appears (a zero value counts as present).

| Field | Present | Share | Non-zero (numeric fields) |
|---|---:|---:|---:|
| record type | 44/44 | 100% |  |
| status | 44/44 | 100% |  |
| address (work location) | 44/44 | 100% |  |
| project description | 44/44 | 100% |  |
| cost of construction | 44/44 | 100% | 44/44 |
| valuation calculator | 0/44 | 0% | 0/44 |
| legacy valuation (KIVA) | 0/44 | 0% | 0/44 |
| square footage | 44/44 | 100% | 44/44 |
| dwelling units | 29/44 | 66% | 29/44 |
| parcel ID | 40/44 | 91% |  |
| fees paid total | 43/44 | 98% | 43/44 |
| issued date (workflow) | 1/44 | 2% |  |
| processing status history | 44/44 | 100% |  |
| inspections | 1/44 | 2% |  |
| owner | 44/44 | 100% |  |
| licensed professional | 36/44 | 82% |  |
| related records (rows) | 8/44 | 18% |  |

### By record type

| Record type | Pages | Valuation (any) | Sq ft | Units | Parcel | Issued date |
|---|---:|---:|---:|---:|---:|---:|
| Residential Addition | 12 | 12/12 | 12/12 | 12/12 | 12/12 | 1/12 |
| Commercial Alteration | 12 | 12/12 | 12/12 | 0/12 | 11/12 | 0/12 |
| Residential New | 9 | 9/9 | 9/9 | 8/9 | 6/9 | 0/9 |
| Residential Alteration | 7 | 7/7 | 7/7 | 7/7 | 7/7 | 0/7 |
| Commercial Conversion | 2 | 2/2 | 2/2 | 0/2 | 2/2 | 0/2 |
| Residential Demolition | 2 | 2/2 | 2/2 | 2/2 | 2/2 | 0/2 |

## Example records

Personal names are left out and addresses are shown at block level, because this file is public.

### BB-202610602 (Residential New, tier 3)

- Opened (search date): 2026-12-08; status: Routed for Review; issued: -
- Location: 1100 block OSBORNE; parcel: 14 01220009088
- Description: Fortas Homes Residence New (RES) One-story single-family residence with a covered front porch and covered rear patio. Th
- Cost of construction: 194,000.00; valuation calculator: -; legacy valuation: -; fees paid: 804.00
- Related records: -; processing history: Accepted
- Square footage: 2059; dwelling units: 1
- Page size: 384 KB raw

### BB-202610542 (Residential Demolition, tier 3)

- Opened (search date): 2026-12-07; status: Routed for Review; issued: -
- Location: 2300 block EL PASO; parcel: 14F00650002043
- Description: 2364 El Paso Rd I (RES) THIS PROJECT CONSISTS OF THE COMPLETE DEMOLITION OF A FIRE-DAMAGED SINGLEFAMILY RESIDENCE. ALL S
- Cost of construction: 3,000.00; valuation calculator: -; legacy valuation: -; fees paid: 275.00
- Related records: -; processing history: Additional
- Square footage: 1853; dwelling units: 1
- Page size: 376 KB raw

### BB-202610719 (Residential Addition, tier 3)

- Opened (search date): 2026-12-10; status: Issued; issued: 11/23/2021
- Location: 100 block EAST LAKE; parcel: 15 204 04 003
- Description: BRYANT HOUSE (V-21-116) (RES) RENOVATION AND ADDITION OF AN EXISTING HOMEIN EAST LAKE. THE EXISTING HOME IS A 3 BEDROOM,
- Cost of construction: 150,000.00; valuation calculator: -; legacy valuation: -; fees paid: 1,385.00
- Related records: 1; processing history: Accepted
- Square footage: 1651; dwelling units: 1
- Page size: 562 KB raw

## Empty, login-walled or truncated pages

- 26TMP-070221: empty (not found by record-number search)
- 26TMP-072510: empty (not found by record-number search)
- 26TMP-073947: empty (not found by record-number search)
- 26TMP-074487: empty (not found by record-number search)
- 26TMP-076344: empty (not found by record-number search)
- 26TMP-077313: empty (not found by record-number search)
- 26TMP-077464: empty (not found by record-number search)
- 26TMP-077765: empty (not found by record-number search)
- 26TMP-078097: empty (not found by record-number search)
- 26TMP-078240: empty (not found by record-number search)
- 26TMP-078306: empty (not found by record-number search)
- 26TMP-078320: empty (not found by record-number search)
- 26TMP-078456: empty (not found by record-number search)
- 26TMP-078496: empty (not found by record-number search)
- 26TMP-078627: empty (not found by record-number search)
- 26TMP-078653: empty (not found by record-number search)
- 26TMP-078703: empty (not found by record-number search)
- 26TMP-078709: empty (not found by record-number search)
- 26TMP-078757: empty (not found by record-number search)
- 26TMP-078812: empty (not found by record-number search)
- 26TMP-078865: empty (not found by record-number search)
- 26TMP-078886: empty (not found by record-number search)
- 26TMP-078892: empty (not found by record-number search)
- 26TMP-078901: empty (not found by record-number search)
- 26TMP-078922: empty (not found by record-number search)
- 26TMP-078948: empty (not found by record-number search)
- 26TMP-079052: empty (not found by record-number search)
- 26TMP-079075: empty (not found by record-number search)
- 26TMP-079087: empty (not found by record-number search)
- 26TMP-079124: empty (not found by record-number search)
- 26TMP-079131: empty (not found by record-number search)
- 26TMP-079144: empty (not found by record-number search)
- 26TMP-079196: empty (not found by record-number search)

## Stops and pauses

- 2026-12-15T22:37:25 pause: Retryable: unexpected export header: '"Date","Record Number","Record Type","Address","Description","Permit Name","Stat'
