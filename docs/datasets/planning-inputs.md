# Planning-stage inputs

Datasets beyond the network models that describe what was known, offered and outaged
around an auction or a DAM run. The Public API's product catalogue
(`GET /api/public-reports`) lists every public product with its EMIL id, report type,
posting frequency and archive depth. The products below are in `archive/products.py`. One
marked fetched is archived as ERCOT sends it and has no parser yet; the rest have
`is_fetched=False`: listed, so the catalog records what ERCOT offers, and not downloaded.
Fetching one means setting `is_fetched=True`, which the daily pull picks up on its next
run; reading it means writing its parser (`PARSERS` in `raw/build.py`) and its note.

The Public API keeps every posting of a product for years (the catalogue's
`archiveDuration`), so a public product can be fetched later, vintage by vintage. An EWS
product is kept for its display window only, so the EWS products here are the ones that
cannot wait.

## What the Public API has

| purpose | products |
|---|---|
| The system price | NP4-523-CD DAM System Lambda (fetched; dam-prices.md) |
| What the DAM does with settlement points that are cut off | NP4-200-CD De-Energized Settlement Points; NP4-158-SG Electrically Similar Settlement Points; NP4-231-CD Electrical Bus Mapping for Heuristic Pricing (fetched; dam-prices.md) |
| Offers, bids and awards, 60 days later | NP3-966-ER 60-Day DAM Disclosure (fetched; dam-disclosure.md); NP3-965-ER 60-Day SCED Disclosure |
| The same, aggregated, two days later | NP3-909-ER 2-Day DAM Bids and Offers; NP3-907-EX 2-Day DAM Energy Curves |
| PTP obligations cleared in the DAM, by settlement point | NP4-194-CD |
| Generation outages | NP1-346-ER Unplanned Resource Outages (fetched); NP3-233-CD Hourly Resource Outage Capacity; NP3-161-CD planned outage capacity margin |
| Reserves: the planned quantities and what cleared in the DAM | NP4-33-CD DAM Ancillary Service Plan; NP4-188-CD DAM Clearing Prices for Capacity; NP4-532-CD DAM Total Ancillary Services Sold (all fetched) |
| Reserves: ERCOT's demand curves, per hour and product as quantity and price points | NP4-212-CD DAM and SCED Ancillary Service Demand Curves (fetched at one posting a day; each posting holds two delivery dates and a date's curves are the same in every posting) |
| Reserves in real time, one weekly workbook each | NP6-795-ER clearing prices for capacity, NP6-794-ER capability available for reserves and NP6-792-ER price adders with the reliability deployments, all by SCED interval (listed; a workbook holds the year to date, and one of each is archived). The same per SCED run: NP6-332-CD, NP6-328-CD, NP6-323-CD |
| Reserves offered and cleared, two days later; the deployment ERCOT assumes | NP3-911-ER and NP3-906-EX, the two-day disclosures of the DAM and of SCED; NP5-526-CD and NP5-520-ER, the deployment factors of the reliability unit commitment; NP3-108 monthly demand response |
| Load as it happened | NP6-235-CD System-Wide Demand; NP6-346-CD by forecast zone; NP6-345-CD by weather zone; NP6-344-CD by study area. No product gives load by bus: NP4-159-CD Load Distribution Factors (fetched; dam-prices.md) give each load's share of its zone |
| Load forecasts | NP3-560-CD seven days ahead by forecast zone, NP3-561-CD by weather zone, NP3-565-CD by model and weather zone, NP3-566-CD by model and study area, each posted hourly; NP3-562-CD within the hour, by weather zone |
| Wind and solar as they happened and as forecast | NP4-732-CD and NP4-737-CD, hourly actual and forecast; NP4-742-CD and NP4-745-CD the same by region; NP4-442-CD and NP4-443-CD the forecasts by model; NP4-751-CD and NP4-752-CD within the hour; NP4-733-CD and NP4-738-CD five-minute actuals |
| Forecast error | not a product: a forecast posting set against the actual, for the lead time the posting's hour gives. The Public API keeps every posting, so every lead time up to seven days can be rebuilt later |
| Real-time counterpart of the DAM shadow prices | NP6-86-CD SCED Shadow Prices and Binding Transmission Constraints |

`scripts/inventory.py` writes one row per product of `archive/products.py` to
`data/reports/inventory/products.csv`: the channel, how long ERCOT keeps it, what the
fetch keeps, the parser, what is archived, and the size a month of it takes.

## What the Public API does not have

- **Transmission outages**: NP3-157-CD, the Consolidated Transmission Outage Report, is
  the Outage Scheduler's proposed, approved, accepted, rejected and withdrawn outages in
  one file, each with its planned and actual dates, its status and the time it was
  submitted. ERCOT reposts the whole report every hour and keeps a posting for days, so
  the fetch keeps a few postings a day (`kept_hours`). It is parsed and has its own note
  (transmission-outages.md). A posting says what the schedule held at its hour; the
  submission times say what was known earlier, for the outages still listed. The CRR package's own Outages file is parsed
  (`raw.crr_outages`) and is the list ERCOT put into that model. NP3-154-CD (high impact
  outages submitted late) and NP3-158-ER (the scheduler's daily comments) are listed.
- **ERCOT's real-time shift factors**: NP6-607-CD, by settlement point, posted every hour.
  Neither the DAM nor the CRR work needs them; they are kept because EWS is their only
  channel, and they are ERCOT's own shift factors to hold ours against. Two postings a day
  are fetched, one before dawn and one in the late afternoon (`kept_hours`); the first
  month was fetched whole. SYS-608-CD, by resource, is listed.
- **CSV and XML.** ERCOT posts some EWS reports twice, as CSV and as XML. Where a listing
  has both, the fetch leaves the XML copies (`fetch.wanted`).
- **CRR auction results**: awards, bids and offers, binding constraints and clearing
  prices. They come over EWS (NP7-803-M, NP7-802-M; crr-auction-results.md).
- **Network models before the first pull.** EWS keeps only the display window, and the
  Public API carries no network model.

## Open questions

- Whether the two-day reports add anything once the 60-day disclosure for the same day
  is in.
