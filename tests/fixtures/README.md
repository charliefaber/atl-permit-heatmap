# Test fixtures

`accela/` holds 22 real Accela detail pages (gzipped HTML) and, for BB-202610719, its saved
side files (related records and fees JSON, inspection pages 2–3). They were chosen to cover
every scoring category, trade and non-permit records, legacy (KIVA-converted) pages, and
edge cases: missing valuation, calculated vs declared value, multiple related records,
a supplemental inspection capture, a parent/child (revision-like) record, and pages that are
not issued yet.

The repo is public, so every fixture was passed through `redact.py`, which removes owner,
applicant, contractor and staff names (and owners' surnames inside project names), phone
numbers, emails, workflow comments, scripts and view state, and floors house numbers to the
hundred block. The script re-parses its output and refuses to write if a collected name
survives. Apart from those fields, the parsed values are identical to the originals.

Sources: the 5 `BB-2026*` pages come from the archive (`data/raw/accela`, tier 3). The
others come from the Phase 0a value-sample pages fetched during recon (the archive did not
yet reach those years when the tests were written).

| Record | Covers |
|---|---|
| BB-202610719 | ADDITION, issued, calculated value, inspections over 3 pages, parent record |
| BB-202610570 | DEMOLITION (not issued yet) |
| BB-202610619 | NEW_CONSTRUCTION with ADU, 3 units |
| BB-202610679 | Commercial conversion, related record |
| BB-202610609 | Commercial alteration, $1.2M declared |
| BB-202501979 | Residential new, not issued (routed for review) |
| BB-202501874 | Residential Express (OTHER) |
| BB-202001485 | Large commercial alteration, declared > calculated |
| BB-202001571 | Multifamily alteration, 48 units, calculated $0 placeholder |
| BB-201501256 | Residential addition 2015 |
| BB-201001027 | Residential new 2010, calculated > declared |
| BB-201000950 | Commercial alteration 2010, calculated value in ASI |
| BB-201000921 | Residential demolition 2010 |
| BE-201001386 | Trade (electrical) 2010 |
| BM-202500941 | Trade (HVAC) 2025 |
| BB-200101578 | Legacy building permit (KIVA), conversion + addition |
| BB-200303800 | Legacy new single-family, KIVA dwelling units gained |
| BLR1-200301559 | Legacy plan-review application (not counted), KIVA valuation |
| ADDH-200801974 | Legacy non-permit (address record) |
| ZLA-202001032 | Business license (non-permit) |
| BA-201501236 | Arborist tree permit (non-permit) |
| QCR-2020-01193 | Plan quality-control review (non-permit), declared value |
