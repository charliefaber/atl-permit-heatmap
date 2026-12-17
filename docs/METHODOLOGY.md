# How the Atlanta Development Activity Map works

This page explains where the numbers on the map come from, what they mean and where they
fall short. It's written for people reading the map, not for programmers. The code is public,
and every rule here lives in two configuration files you can read for yourself:
`pipeline/config.yaml` has the weights and thresholds, and `pipeline/crosswalk.yaml` has the
rules for sorting permits into types.

## Where the data comes from

Since the late 1990s the City of Atlanta has issued building permits through an online
system called Accela. In December 2026 the city moved to a new system (OPAL). Before the old
one went offline, I saved a copy of its public records. That means the search results for
every week back to December 1999, plus the detail page of each permit, with its cost, size,
inspections and processing history. I also used the city's open-data permit layers, which add
map coordinates and, for some years, the declared project cost.

The script that saved the records only read public pages, slowly and one at a time. It never
logged in and never got around any access control.

## Which records count

The city's system holds plenty of records that aren't construction. Business licenses,
tree-removal permits, complaints, records requests, zoning letters and online
pre-applications are all in there. I kept them, but none of them make it onto the map.

For construction permits, only issued permits count. Applications that were voided,
withdrawn, cancelled, denied or never issued are left out, and so are records the city marked
as duplicates. A permit counts in the quarter it was issued.

Each permit goes into one of six categories.

| Category | Examples |
|---|---|
| New construction | a new house, apartment building, office tower |
| Demolition | tearing down a house or building |
| Addition | adding rooms or floors to an existing building |
| Major renovation | alterations, conversions, interior build-outs, and any other building permit worth $250,000 or more (in 2026 dollars) |
| Trade | electrical, plumbing, HVAC, low-voltage, fire-sprinkler, solar, temporary power |
| Other | small building work (fences, decks, pools, repairs), signs, site and land work |

Permits from before about 2010 were converted from an older system, and they all carry the
same generic type. For those I go by the permit-number prefix and the description. "Erect a
single family dwelling," for example, counts as new construction.

## Location

Where the city's open data has coordinates for a permit, that's where it goes on the map.
Otherwise I look up its street address with the US Census Bureau's free geocoder. Permits
outside the city limits (using the city's own boundary file) are left off. That includes most
of Hartsfield-Jackson airport, which sits outside the official city limits.

The grid view groups permits into cells of about 0.7 km² (the H3 hexagonal grid at resolution
8). Zoomed out, the cells are bigger (resolution 7, about 5 km²), and zoomed in they're smaller
(resolution 9, about 0.1 km²). The grid is drawn as a heatmap at every zoom level, which blends
neighboring cells so you can see where activity concentrates. Change scores get the same
treatment, with one heat layer for places above their usual level, one for places below and
one for new activity. Places close to their usual level are left clear. The neighborhood view
uses the city's official boundaries.

To protect privacy, nothing on the map shows a residential house number. Addresses only
appear as a block, like "700 block Brookline St SW." Owner, applicant and contractor names are
never published, and neither are the free-text work descriptions, since older ones often
include names and phone numbers.

## The numbers on the map

### Weighted activity

Not every permit means the same amount of change. A new apartment building changes a block
a lot more than a new water heater does. So each permit earns points:

points = category weight × value factor, plus a bonus for new homes

The category weights are 5 for demolition and new construction, 2 for additions and major
renovations, 0.5 for other and 0.2 for trade work.

The value factor is 1 + log₁₀(1 + project value ÷ $10,000). A $90,000 project gets a factor
of 2, a $990,000 project gets 3 and a $99 million project gets about 5. The logarithm keeps a
stadium from drowning out a whole neighborhood. The factor is also capped at the 99th
percentile of all permits.

New residential construction earns one extra point per dwelling unit, up to 20.

A lot of permits have no recorded value, and how many depends on the year and the source. If
I left those out, the index would rise and fall with the city's record-keeping instead of
with construction. So a permit without a usable value gets the typical (median) value factor
for its category. That only applies to the weighted index. The dollar figures never fill in
missing values.

An area's weighted activity for a quarter is the total points of every permit issued there
that quarter.

### Change

The change score compares the last four quarters with what's normal for that place:

change = average weighted activity over the last 4 quarters ÷ the area's long-run quarterly
average before them

A change of 1.0 means about as busy as usual, 2.0 means twice as busy and 0.5 means half. The
long-run average uses every available quarter before the last four, COVID years included.
Places with almost no past activity (less than 3 points a year) would get huge ratios that
don't mean anything, so I label those as new activity instead. I also compute a z-score, which
is how many standard deviations the recent level sits from the long-run average, for anyone
who wants it.

### Permit value

Besides the activity index, the map shows dollars. Everything is in 2026 dollars, adjusted
with the US consumer price index (CPI-U).

Total value is the sum of project values, with no cap. Value coverage is the share of permits
that list a usable value. Where fewer than half do, neighborhoods are hatched, and their dollar
figures should be read as incomplete.

When a permit has both the value the applicant declared and the city's own calculated value, I
use the city's. Values under $100 are placeholders, so they count as missing. A revised permit
only adds the increase over the original, never the full value a second time. When a big
project is split into phase permits that add up to the master permit, I count the phases and
not the master. Values that look like typos (over $500 million, or more than 50 times the
typical value for that kind of permit that year) are flagged for me to review by hand and
left out of the dollar totals until I've checked them.

### Teardowns

A teardown and rebuild is a demolition followed by new construction on the same parcel, or
at the same address, within 36 months. Each area's detail panel counts them.

## Time windows, colors and rankings

The map always shows the 12 months ending at the month on the slider. One month in one small
grid cell is often just one or two permits, while a full year shows the real pattern and
evens out the seasons. Change scores cover the 12 months up to the end of the latest complete
quarter.

The color steps are set once for each metric, using every 12-month window in fully archived
months. That way a color means the same amount in 2012 as it does in 2026. The seven steps are
spaced evenly on a log scale, from the typical (median) area up to the busiest 2%. Quiet places
end up sharing the lightest color, and busy places stay easy to tell apart.

Neighborhoods vary a lot in size, so their colors are per 100 acres. The totals in the lists
and the detail panel are plain totals. Grid cells are all the same size, so they don't need
this.

Picking permit types (New and Demolition, say) recalculates every number from the same
monthly totals, change scores included. Change scores for a subset of types aren't adjusted
for the 2026 system switch. The all-permits scores are.

"What stands out" ranks neighborhoods for the period on screen. It lists the largest totals,
the biggest increases and decreases compared with the previous period of the same length, and
the largest change scores. The increase and decrease lists only include neighborhoods whose
earlier total was at least the median for all neighborhoods, so a jump from 1 permit to 5
doesn't land at the top. These lists describe the records. They don't explain them.

## Every year is included, unaltered

The map covers every year the records exist, with nothing removed or adjusted away.

The pandemic affected 2020 and 2021. Permitting dipped in spring 2020 and came back unevenly.
I keep those quarters in every number and every baseline, and the timeline marks them.
Dropping them would be a choice about what counts as normal, and keeping them is the more
transparent default. The validation report (`docs/VALIDATION.md`) shows the citywide chart
through that period and how much the top areas' change scores would shift if the COVID
quarters were left out.

Some periods are only partly covered by the saved records. The earliest Accela years are one
example, and weeks my archive hadn't finished saving are another. Those quarters stay on the
map, marked "partial coverage." A missing week looks the same as a week with zero permits, so
partly covered quarters aren't used to calculate the long-run average.

In December 2026 the city switched permit systems. The quarters around the switch reflect new
software, a backlog and a pause, not necessarily a change in construction. For two quarters
on either side of the switch, each area's change score is divided by the citywide change, so a
citywide dip doesn't look like a local slowdown. I also flag any quarter where citywide
activity is more than 30% off the year before.

## Limitations

Values are sparse. The city's open data only has project values for some years (2009–2014 and
from late 2022, with a gap from late 2024 to late 2025). For other years, values come only from
permit detail pages, and records from before about 2009 almost never have one. Dollar maps for
those years are incomplete, so check the coverage hatching.

Records converted from the city's previous system between April 2009 and 2010 often have no
status at all. I count them like the other converted records rather than lose most of a year.

Where I didn't save a permit's detail page, I don't know its exact issue date, and I use the
date from the city's search results instead. That's usually the application date or the last
update, so a permit can land in a neighboring quarter.

Categories come from the permit type and keywords in the description. Some permits will be
sorted wrong, especially old ones with short descriptions.

The ranking of the most active areas depends on the weights. To check how much, I recalculate
the top 20 areas with all weights equal and again with no value factor. The validation report
gives the overlap. When fewer than half the top areas hold up under a variant, the report says
so, and the map's top areas should be taken as a rough guide.

Geocoding isn't perfect. About 8% of addresses couldn't be matched, and some matches are
approximate. Unmatched permits count toward citywide totals but not toward any area.

Finally, a permit isn't construction. It shows that someone planned work and the city approved
it, not that the work happened or got finished. Some permits expire unused, and some work is
done without one.
