# How the Atlanta Development Activity Map works

This page explains where the numbers on the map come from, what each one means, and
where they fall short. It's written for readers, not programmers. The code that does all
of this is public, and every rule described here sits in one configuration file you can
read: `pipeline/config.yaml` (weights and thresholds) and `pipeline/crosswalk.yaml`
(how permit types are classified).

## Where the data comes from

The City of Atlanta has issued building permits through an online system called Accela
since the late 1990s. In December 2026 the city moved to a new system (OPAL). Before the
old one went offline, we saved a copy of its public records: the search results for every
week since December 1999, and the detail page of each permit (cost, size, inspections,
processing history). We also used the city's open-data permit layers, which add map
coordinates and, for some years, the declared project cost.

We only read public pages, slowly, one at a time. We never logged in and never got around
any access control.

## Which records count

The city's system holds many record types that are not construction: business licenses,
tree-removal permits, complaints, records requests, zoning letters and online
pre-applications. We keep them, but they never enter the map.

For construction permits, **only issued permits count**. Applications that were voided,
withdrawn, cancelled, denied or never issued are left out, and so are records the city
marked as duplicates. A permit counts in the quarter it was **issued**.

Each permit is placed in one of six categories:

| Category | Examples |
|---|---|
| New construction | a new house, apartment building, office tower |
| Demolition | tearing down a house or building |
| Addition | adding rooms or floors to an existing building |
| Major renovation | alterations, conversions, interior build-outs, and any other building permit worth $250,000 or more (in 2026 dollars) |
| Trade | electrical, plumbing, HVAC, low-voltage, fire-sprinkler, solar, temporary power |
| Other | small building work (fences, decks, pools, repairs), signs, site and land work |

Permits from before about 2010 were converted from an older system and all carry the same
generic type, so we classify them from their permit-number prefix and their description
(for example "Erect a single family dwelling" is new construction).

## Location

Each permit is placed on the map using the coordinates published in the city's open
data where they exist. Otherwise we look up its street address with the US Census
Bureau's free geocoder. Permits that fall outside the city limits (from the city's own
boundary file) are left off the map. That includes much of Hartsfield-Jackson airport,
which lies outside the official city limits polygon.

The map groups permits into grid cells about 0.7 km² in size (the H3 hexagonal grid at
resolution 8), with larger cells (resolution 7, about 5 km²) farther out and smaller ones
(resolution 9, about 0.1 km²) close in. Zoomed out, the map shades the city as a smooth
gradient that blends neighboring cells to show where activity concentrates; zoomed in, each
cell is a circle whose area is proportional to its value. Change scores are always circles,
colored by direction. Neighborhood totals use the city's official boundaries.

To protect privacy, nothing published shows a residential house number: addresses appear
only as a block ("700 block Brookline St SW"). Owner, applicant and contractor names are
never published, and neither are the permits' free-text work descriptions, because older
ones often contain names and phone numbers.

## The numbers on the map

### Weighted activity

Not every permit means the same amount of change. A new apartment building changes a
block more than a water-heater replacement. So each permit earns **points**:

**points = category weight × value factor (+ a bonus for new homes)**

- **Category weights:** demolition 5, new construction 5, addition 2, major renovation 2,
  other 0.5, trade 0.2.
- **Value factor:** 1 + log₁₀(1 + project value ÷ $10,000). A $90,000 project gets a factor
  of 2, a $990,000 project gets 3, and a $99 million project about 5. The logarithm keeps a
  stadium from drowning out a neighborhood. The factor is also capped at the 99th
  percentile of all permits.
- **New homes:** new residential construction earns one extra point per dwelling unit,
  up to 20.
- **Permits without a usable value** get the typical (median) value factor for their
  category. Many permits have no recorded value, and how many depends on the year and
  the source. Without this rule the index would rise and fall with record-keeping rather
  than with construction. This applies only to the weighted index: the dollar figures
  below never fill in missing values.

An area's **weighted activity** for a quarter is the sum of the points of all permits
issued there that quarter.

### Change

The **change score** compares the last four quarters with what is normal for that place:

**change = average weighted activity over the last 4 quarters ÷ the area's long-run
quarterly average before them**

A change of 1.0 means "about as busy as usual", 2.0 means twice as busy, 0.5 half. The
long-run average uses every available quarter before the last four, including the
COVID years. Places with almost no past activity (less than 3 points a year) would get
huge, meaningless ratios, so they are labelled **new activity** instead. For the
methodology-minded we also compute a z-score (how many standard deviations the recent
level is from the long-run average).

### Permit value

Alongside the activity index, the map shows dollars, in 2026 dollars (adjusted with the
US consumer price index, CPI-U):

- **Total value:** the sum of project values. No cap, the real number.
- **Value coverage:** the share of permits that have a usable value. Where fewer than half
  do, neighborhoods are hatched and circles are drawn as hollow rings: treat their dollar
  figures as incomplete.

Where a permit has both the value the applicant declared and the city's own calculated
value, we use the city's calculation. Values under $100 are placeholders and count as
missing. A revised permit only adds the increase over the original, never the full value
again. When a large project is split into phase permits whose values add up to the master
permit, we count the phases and not the master. Values that look like typing errors
(over $500 million, or more than 50 times the typical value for that kind of permit that
year) are flagged for manual review and left out of the dollar totals until checked.

### Teardowns

A **teardown → rebuild** is a demolition followed by new construction on the same parcel
(or the same address) within 36 months. Each area's detail panel counts them.

## Time windows, colors and rankings

- **Time window.** The map always shows the 12 months ending at the month on the slider. One
  month of permits in one small grid cell is often just one or two records; a year shows the
  pattern reliably and evens out the seasons. Change scores cover the 12 months to the end of
  the latest complete quarter.
- **Colors.** The color steps are set once for each metric, from every 12-month window in
  fully archived months. A color therefore means the same amount in 2012 as in 2026. The seven
  steps are spaced evenly on a log scale from the typical (median) area to the busiest 2%, so
  quiet places share the lightest color and busy places stay distinguishable from one another.
- **Neighborhoods.** They differ a lot in size, so neighborhood colors are per 100 acres.
  Totals in the lists and the detail panel are plain totals. Grid cells are all the same size.
- **Permit types.** Picking types (for example New and Demolition) recomputes every number,
  including change scores, from the same monthly totals. Change scores for a subset of types
  are not adjusted for the 2026 system migration; the all-permits scores are.
- **"What stands out"** ranks neighborhoods for the period on screen: the largest totals, the
  largest increases and decreases against the previous period of the same length, and the
  largest change scores. The increase and decrease lists only include neighborhoods whose
  earlier total was at least the median of all neighborhoods, so a jump from 1 permit to 5
  doesn't top the list. These are descriptions of the records, not explanations of them.

## Every year is included, unaltered

The map covers every year the records exist, unchanged.

- **COVID-19.** 2020 and 2021 were affected by the pandemic. Permitting dipped in spring
  2020 and recovered unevenly. We keep those quarters in every number and in every
  baseline, and we mark them on the timeline. Leaving them out would be a choice about
  what "normal" is. Keeping them in is the transparent default. The validation report
  (`docs/VALIDATION.md`) shows the citywide chart through the period and how much the top
  areas' change scores would move if COVID quarters were excluded.
- **Partial years.** Some periods are only partly covered by the saved records, for
  example the earliest Accela years, or weeks our archive had not finished saving. Those
  quarters stay on the map, marked "partial coverage". Because a missing week looks like a
  week with zero permits, partially covered quarters are not used to compute the
  long-run average.
- **The 2026 system change.** In December 2026 the city switched permit systems. The
  quarters around the switch reflect a change of software, a backlog and a pause, not
  necessarily a change in construction. In those quarters (two either side) each area's
  change score is divided by the citywide change, so a citywide dip doesn't read as local
  cooling. We also flag any quarter where citywide activity is more than 30% off the
  previous year.

## Limitations

- **Values are sparse.** The city's open data has project values only for some years
  (2009–2014 and from late 2022, with a gap from late 2024 to late 2025). For other years
  values come only from permit detail pages, and older records (before about 2009) almost
  never have one. Dollar maps for those years are incomplete. Check the coverage hatching.
- **2009 conversions.** Records converted from the city's previous system between April
  2009 and 2010 often carry no status at all. We count them, like the other converted
  records, rather than lose most of a year.
- **Issue dates.** Where we have not saved a permit's detail page, we don't know its exact
  issue date, and we use the date shown in the city's search results instead. That is
  usually the application or last-update date, so a permit can land in a nearby quarter.
- **Classification is rule-based.** Categories come from the permit type and keywords in
  the description. Some permits will be misclassified, especially old ones with short
  descriptions.
- **The ranking of the most active areas is sensitive to the weights.** We check this by
  recomputing the top 20 areas with all weights equal and with no value factor. The
  validation report gives the overlap. When fewer than half the top areas survive a
  variant, we say so there, and the map's top areas should be read as indicative.
- **Geocoding is imperfect.** About 8% of addresses could not be matched, and some
  matches are approximate. Unmatched permits count toward citywide totals but not toward
  any area.
- **Permits are not construction.** A permit shows intent and approval, not that work
  happened or finished. Some permits expire unused, and some work is done without one.
