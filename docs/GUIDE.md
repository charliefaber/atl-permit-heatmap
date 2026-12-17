# Atlanta Development Activity Map: how to use it and how it works

The map shows where the City of Atlanta has issued building permits, month by month, since
late 1999. Every permit for a new house, a demolition, an addition, a kitchen remodel or a
new water heater leaves a record. Put on a map, those records show where the city is being
built, rebuilt and repaired, and how that has moved over 27 years.

## Using the map

**The map opens on the last 12 months.** The shading shows where permits concentrate:
darker means more. It stays a heatmap at every zoom level, and the grid cells get smaller as
you zoom in. Hover over any spot for its numbers; click it for details.

**Three things to show** (top of the panel):

| Button | What it shows |
|---|---|
| **Permits** | How many permits were issued in the 12 months. |
| **Value ($)** | The total declared cost of the projects, in 2026 dollars. Many permits list no value (see "Limits"); where fewer than half do, neighborhoods are hatched. |
| **Change** | How the last 12 months compare with each area's own long-run average. Blue is above its usual level, orange below, and places near their usual level are left clear; 2× means twice its usual activity. Large projects count for more than small repairs here, so one apartment building outweighs a dozen water heaters. |

**Permit types.** Pick one or more of New, Demolition, Renovation, Addition, Trade and
Other to see only those. With none picked, the map shows all permits. Try **New** and
**Demolition** together to see where old buildings are being replaced.

**Map by.** *Grid* splits the city into equal cells of about 0.7 km² (smaller as you zoom
in). *Neighborhood* uses the city's 240-plus official neighborhoods, colored per 100 acres
so large and small neighborhoods compare fairly.

**Time.** Drag the slider at the bottom to any month since 1999; the map shows the 12 months
ending there. The bars behind the slider are the citywide total for each month. Press ▶ to
play through the years. Shaded bands mark COVID-19 (2020–21), the city's 2026 switch to a new
permit system, and periods with incomplete records.

**What stands out.** The panel lists, for the period on screen, the neighborhoods with the
most activity, the biggest increases and decreases against the previous 12 months, and those
furthest above their long-run average. Click a name to go there. Increases only count
neighborhoods that already had a typical amount of activity, so a jump from 1 permit to 5
doesn't top the list.

**Details.** Clicking an area opens its panel: permits and value for the period, a quarterly
chart against its long-run average (click a bar to jump there), the mix of permit types,
teardowns followed by rebuilds, and the largest projects of the year.

**Sharing.** The address bar always holds the current view. *Copy link to this view* gives a
link that opens exactly what you see. *View as table* lists the top 25 areas.

## How it works

**The records.** The city ran its permits through a system called Accela from the late 1990s
until December 2026, when it moved to a new system. Before the old one went offline we saved
its public search results for every week since December 1999: about 1.4 million records. We
added the city's open-data permit layers, which supply map coordinates and, for some years,
project values.

**What counts.** Only issued construction permits. Business licenses, complaints, tree
permits, records requests and plan reviews are left out, and so are applications that were
voided, withdrawn, denied or never issued. That leaves about 845,000 permits inside the city
limits with a usable location. Each permit is sorted into one of six types from its permit
type, its permit number and, for the oldest records, its description.

**Where.** Each permit is placed by its coordinates or, failing that, by its address through
the US Census geocoder. Permits are then counted in a hexagonal grid (Uber's H3 system) and in
the city's official neighborhood boundaries.

**When.** A permit counts in the month it was issued. Where the issue date isn't in the saved
records, the date in the city's search results stands in.

**Money.** Values are converted to 2026 dollars with the consumer price index. Placeholder
values (under $100) and likely typos (over $500 million, or 50 times the usual value for that
kind of permit that year) are left out of the totals.

**Change scores.** Each permit earns points by type and size (a new building more than a
repair, a $5 million project more than a $50,000 one, with a cap). An area's change score is
its points over the last four quarters divided by its average over the long run. Areas with
too little history get no score. Quarters with missing records are left out of the average,
because a missing week would look like a quiet one.

The full rules, with every weight and threshold, are on the
[methodology page](METHODOLOGY.md).

## Limits

- **Permits are not construction.** A permit records approval, not that work happened. Some
  permits expire unused, and some work is done without one.
- **Values are patchy.** Fewer than 1 in 25 permits on the map lists a value. Values are
  fairly complete for 2009–2014 and from late 2022, and mostly missing in between. Treat
  dollar figures outside those years as incomplete; the hatching says where.
- **Dates can be approximate.** For most permits before 2022 the exact issue date isn't in the
  saved records, so a permit may land a month or two from when it was issued.
- **Categories are rule-based.** They come from permit types and numbers, and some permits
  will be misclassified, especially old ones.
- **Location.** About 8% of addresses could not be placed; they count in citywide totals but
  not on the map.
- **The records reflect the city's systems.** The 2026 switch to the new permit system shows
  up as a dip that is about software and backlog, not construction. It is marked on the
  timeline.

## Privacy

Nothing on the map identifies a person. Residential addresses appear only as a block
("700 block Brookline St SW"). Owner, applicant and contractor names are never published,
and neither are the free-text work descriptions, which often contain names and phone numbers.

## Sources

City of Atlanta Accela Citizen Access (public search records) and the City of Atlanta open
data portal (building permits, neighborhood boundaries). Basemap © OpenStreetMap
contributors, served by OpenFreeMap. Transit and BeltLine lines: City of Atlanta Department of
City Planning GIS. Inflation adjustment: US Bureau of Labor Statistics CPI-U.
