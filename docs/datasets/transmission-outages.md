# Transmission outages: the Consolidated Transmission Outage Report (NP3-157-CD)

## What it is and why we use it

The Outage Scheduler in one file: every proposed, approved, accepted, rejected, withdrawn
and cancelled transmission outage, one row per outage and piece of equipment, with its
planned and actual start and end, its status, when it was submitted, and the equipment
(a line, a transformer, a series device, a breaker, a disconnect, a load, a capacitor).

It is here because the DAM's hourly models carry the scheduler's outages (the DAM README;
TOP-03), and the price check found days where the DAM cleared with a branch in a state
the posted model does not have. The report says what the scheduler held at each posting,
so it can say which posting the models follow and what changed before the DAM ran
(`checks/outage_schedule.py`).

## Source and capture

EWS only, ECEII. ERCOT reposts the whole report every hour and keeps a posting for days,
so history cannot be backfilled. The fetch keeps a few postings a day (`kept_hours` in
`archive/products.py`): the one before the DAM models are posted, which the models follow,
and the mid-morning ones between which the DAM's own network stops taking changes, as far
as the check has measured. The CSV copy is fetched, not the XML.

## Package layout

A zip with one CSV.

## What we parse

`raw.transmission_outages` (`raw/transmission_outages.py`): the file's columns in snake
case. ERCOT's timestamps stay text, as Central wall-clock time; the deviations, the
voltage level, the equipment id (`teid`) and the restoration time are numbers. A posting
is told from another by its `doc_id`, and its posting time is in the catalog.

## Decisions

- **Every posting is kept whole.** Consecutive postings repeat nearly every row, and a
  table holding each distinct row once would be smaller, but the archive keeps ERCOT's
  files as sent and the raw table is one file's rows. No core table yet.
- **Which rows take a DAM branch out** (TOP-14) is a rule of the check, measured against
  the posted models: an approved or accepted outage of a line, a transformer or a series
  device whose planned window covers the whole hour and that has not ended before it.
- **How a row names a DAM branch** (TOP-14): a line or a series device by its equipment
  name, a transformer by its substation and equipment name, compared as `name_key`.

## ERCOT quirks

- A breaker or a disconnect on outage can take a line out with no row for the line. The
  DAM model has no breakers, so such a branch is posted out and not scheduled out by the
  rule; the check counts these.
- A cancelled, rejected or withdrawn outage stays in the report with its planned times.
- An outage that ended keeps its status and its planned window; its actual end says it
  is over.
- A free-text field can hold a comma, quoted.
