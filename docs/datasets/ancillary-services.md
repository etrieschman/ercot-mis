# Ancillary services: demand curves, plan and what cleared (NP4-212-CD, NP4-33-CD, NP4-188-CD, NP4-532-CD)

## What it is and why we use it

What ERCOT publishes about the reserves it buys. The demand curves (NP4-212-CD) are the
curves the DAM and SCED clear each ancillary service against since Real-Time
Co-optimization began: for every delivery hour and product, a list of numbered points,
each a quantity and a price. The plan (NP4-33-CD) is the quantity of each product ERCOT
intends to procure per hour. The clearing prices for capacity (NP4-188-CD) and the
quantities sold (NP4-532-CD) are what the DAM cleared against the curves.

They are here for the flexible load research (`~/dev/flexload`), which builds reserve
demand curves of its own and needs ERCOT's numbers to hold them against. Nothing in the
network layers reads them.

## Source and capture

The Public API archive, like the DAM prices (dam-prices.md). The plan, the prices and the
quantities sold are small and fetched daily. A posting of the curves holds two delivery
dates and is megabytes, and the Public API keeps every posting for years, so NP4-212-CD is
listed and not fetched: a sample was archived by hand (the first weeks of the curves and a
few recent days). Fetching more means setting `is_fetched=True` for the run.

## Package layout

A zip with one CSV. The plan covers a week of delivery dates per posting; the prices and
the quantities sold cover one; the curves cover the posting day and the next.

## What we parse

The header picks the table (`raw/ancillary_services.py`): `as_demand_curves`,
`dam_as_plan`, `dam_as_prices`, `dam_as_sold`. `delivery_date`, `hour_ending` and the
flag for the repeated hour of the autumn clock change stay as ERCOT writes them; numbers
are cast.

## Decisions

- **Files, not the API's JSON rows**, as for every other product.
- **No core table.** A curve is a list of points and nothing in core joins to it. A
  consumer reads `session.raw("as_demand_curves")` and takes the latest posting of a
  delivery date.

## ERCOT quirks

- The newer reports name the product `ASType` and flag the repeated hour with
  `RepeatedHourFlag`; the older ones say `AncillaryType` and `DSTFlag`. The raw tables
  keep each file's own names (`as_type`, `ancillary_type`).
- The quantities sold split a product by how it is provided (several sub-types of one
  product), so their product codes are not the plan's.
- A delivery date appears in several postings of the plan and of the curves. In the
  archived sample of the curves, a date's curves are the same in every posting that
  carries it, so one posting a day holds every date. The plan is not compared.

## Validation

`tests/test_raw_parsers.py` parses a synthetic file of each kind. No check compares these
tables with anything yet.

## Open questions

- How ERCOT builds the curves: the Protocols section and the methodology document that
  define them have not been read here.
- Whether the points of a curve are a step function or are joined by lines.
- The real-time side: the weekly workbooks of real-time clearing prices for capacity,
  capability and price adders (NP6-795-ER, NP6-794-ER, NP6-792-ER) are listed, with one
  workbook of each archived, and not parsed. A workbook holds the year to date, a sheet
  per month and a row per SCED run, so the last workbook of a year is the year. The price
  adder workbook also carries what ERCOT deployed outside SCED in each interval: load
  resources, Emergency Response Service, DC tie and block load transfer changes, and the
  capacity of units committed for reliability.
