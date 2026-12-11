"""The posted service states against the Outage Scheduler (TOP-03, TOP-14): which posting of the outage report do a day's
hourly models follow, and what changed after it?

ERCOT's DAM models carry the Outage Scheduler's outages, and the Consolidated Transmission Outage Report (NP3-157-CD)
is the whole scheduler at each posting. For one operating day this check takes every archived posting of the two days
before it and of the day itself, reads from each the branch-hours it takes out, and counts how those agree with the
states the hourly models post. The posting that agrees best is the one the models follow. For each later posting of the
day before, the day the DAM runs, it lists the branch-hours whose scheduled state has changed since, and rebuilds the
prices of those hours with the changes applied (``checks/service_state.py``): prices closer under a later schedule say
the DAM cleared on it and not on the posted models. The check changes no network.
"""

from __future__ import annotations

from datetime import date, timedelta

import polars as pl

from ..clock import ZONE
from ..core.match import name_key
from ..out.shift_factors import DcSystem
from . import quantiles, write_report
from .service_state import put_in, residual_on

APPLIED = ("Apprv", "Accpt")  # the outage statuses the hourly models carry (TOP-14)
BRANCH_TYPES = ("LN", "XF", "SC")  # lines, transformers and series devices: the equipment a DAM branch is


def branch_key() -> pl.Expr:
    """An outage row's DAM branch, as the ``name_key`` of its branch id (TOP-14): a line or a series device by its
    equipment name, a transformer by its substation and equipment name."""
    transformer = pl.concat_str("equipment_from_station_name", pl.lit("_"), "equipment_name")
    return name_key(pl.when(pl.col("equipment_type") == "XF").then(transformer).otherwise(pl.col("equipment_name")))


def instant(column: str) -> pl.Expr:
    """ERCOT's Central wall-clock text as a UTC instant; a time the spring clock change skips is null."""
    naive = pl.col(column).str.to_datetime("%m/%d/%Y %H:%M:%S", strict=False)
    return naive.dt.replace_time_zone(ZONE, ambiguous="earliest", non_existent="null").dt.convert_time_zone("UTC")


def scheduled_out(outages: pl.DataFrame, hours: pl.DataFrame) -> pl.DataFrame:
    """The (``key``, ``hour``) pairs one posting takes out (TOP-14): an approved or accepted outage of a branch whose
    planned window covers the whole hour and that has not ended before the hour starts. ``outages`` are raw rows;
    ``hours`` has ``hour``, ``start`` and ``end``."""
    rows = (outages.filter(pl.col("outage_status").is_in(APPLIED) & pl.col("equipment_type").is_in(BRANCH_TYPES))
            .select(branch_key().alias("key"), instant("planned_start_date").alias("planned_start"), instant("planned_end_date").alias("planned_end"),
                    instant("actual_end_date").alias("actual_end")))
    covered = (pl.col("planned_start") <= pl.col("start")) & (pl.col("planned_end") >= pl.col("end")) & ~(pl.col("actual_end") <= pl.col("start")).fill_null(False)
    return rows.join(hours, how="cross").filter(covered).select("key", "hour").unique()


def run(session, day: date) -> dict | None:
    """One operating day; writes ``data/reports/outage_schedule/<day>.json``. None when the day has no model or no posting
    of the outage report is archived for the two days before it."""
    snaps = [session.snapshot(sid) for sid in session.hour_ids(day)]
    listed = session.catalog.documents("NP3-157-CD").filter(pl.col("is_archived")).with_columns(pl.col("posted_at").dt.convert_time_zone(ZONE))
    listed = listed.filter(pl.col("posted_at").dt.date().is_between(day - timedelta(days=2), day)).sort("posted_at")
    if not snaps or listed.filter(pl.col("posted_at").dt.date() < day).is_empty():
        return None
    hours = pl.DataFrame({"hour": [s["hour"] for s in snaps], "start": [s["interval_start_utc"] for s in snaps]}).with_columns((pl.col("start") + pl.duration(hours=1)).alias("end"))
    states = pl.concat([session.core_rows("branch", s["snapshot_id"]).select(name_key(pl.col("branch_id")).alias("key"), "branch_id", "is_in_service", pl.lit(s["hour"]).alias("hour"))
                        for s in snaps])
    outages = session.raw("transmission_outages").filter(pl.col("doc_id").is_in(listed["doc_id"].implode())).collect()
    named = states.join(outages.filter(pl.col("equipment_type").is_in(BRANCH_TYPES)).select(branch_key().alias("key")).unique(), on="key")

    postings, out_by_posting = [], {}
    for doc_id, posted_at in listed.select("doc_id", "posted_at").rows():
        out = scheduled_out(outages.filter(pl.col("doc_id") == doc_id), hours).with_columns(pl.lit(True).alias("is_scheduled_out"))
        both = named.join(out, on=["key", "hour"], how="left").with_columns(pl.col("is_scheduled_out").fill_null(False))
        disagree = both.filter(pl.col("is_in_service") == pl.col("is_scheduled_out"))
        out_by_posting[posted_at] = both
        postings.append({"posted_at": posted_at, "posted_out_and_scheduled_out": both.filter(~pl.col("is_in_service") & pl.col("is_scheduled_out")).height,
                         "posted_out_not_scheduled": disagree.filter(~pl.col("is_in_service")).height,
                         "posted_in_service_scheduled_out": disagree.filter(pl.col("is_in_service")).height,
                         "branch_hours_disagreeing": disagree.height, "branches_disagreeing": disagree["key"].n_unique()})
    followed = min(postings, key=lambda p: (p["branch_hours_disagreeing"], p["posted_at"]))
    result = {"day": day, "hours": hours.height, "branches_named_by_an_outage_row": named["key"].n_unique(), "branch_hours_named": named.height,
              "postings": postings, "followed_posting": followed["posted_at"]}

    was = out_by_posting[followed["posted_at"]].rename({"is_scheduled_out": "was_scheduled_out"})
    result["later_postings_of_the_day_before"] = []
    for posted_at in (p["posted_at"] for p in postings if p["posted_at"].date() == day - timedelta(days=1) and p["posted_at"] > followed["posted_at"]):
        changed = was.join(out_by_posting[posted_at].select("key", "hour", "is_scheduled_out"), on=["key", "hour"]).filter(pl.col("was_scheduled_out") != pl.col("is_scheduled_out"))
        result["later_postings_of_the_day_before"].append({
            "posted_at": posted_at, "branch_hours_no_longer_scheduled_out": changed.filter(pl.col("was_scheduled_out")).height,
            "branch_hours_newly_scheduled_out": changed.filter(pl.col("is_scheduled_out")).height,
            "branches": [{"branch_id": b, "newly_scheduled_out": bool(out), "hours": sorted(h)}
                         for b, out, h in changed.group_by("branch_id", "is_scheduled_out").agg("hour").sort("branch_id").rows()],
            "prices": _prices(session, snaps, changed)})
    write_report(session, "outage_schedule", str(day), result)
    return result


def _prices(session, snaps: list[dict], changed: pl.DataFrame) -> list[dict]:
    """For each hour with a branch whose posted state differs from its newly scheduled one: the price residual on the posted
    network and with those branches' states changed. A branch to put in service is placed from a network that has it
    (``service_state.put_in``): another hour of the day, or the latest earlier DAM hour; one that none has is counted as
    not placed."""
    changed = changed.filter(pl.col("is_in_service") == pl.col("is_scheduled_out"))  # the posted state is not the newly scheduled one
    if changed.is_empty():
        return []
    nets = {s["hour"]: session.network(s["snapshot_id"]) for s in snaps}
    donors = {}
    for branch_id in changed.filter(~pl.col("is_scheduled_out"))["branch_id"].unique():
        donors[branch_id] = next((n for n in nets.values() if branch_id in n.branches["branch_id"]), None)
        if donors[branch_id] is None:
            earlier = session.core("branch").filter((pl.col("branch_id") == branch_id) & pl.col("is_in_service") & pl.col("snapshot_id").str.starts_with("dam:")
                                                    & (pl.col("snapshot_id") < snaps[0]["snapshot_id"])).select(pl.col("snapshot_id").max()).collect().item()
            donor = session.network(earlier) if earlier is not None else None
            donors[branch_id] = donor if donor is not None and branch_id in donor.branches["branch_id"] else None
    out = []
    for snap in snaps:
        rows = changed.filter(pl.col("hour") == snap["hour"])
        net = nets[snap["hour"]]
        residual = residual_on(session, snap["snapshot_id"], net) if rows.height else None
        if residual is None:
            continue
        network, not_placed = net, 0
        for branch_id in rows.filter(~pl.col("is_scheduled_out"))["branch_id"]:
            placed = put_in(network, donors[branch_id], branch_id) if donors[branch_id] is not None else None
            network, not_placed = (placed, not_placed) if placed is not None else (network, not_placed + 1)
        index = dict(net.branches.select("branch_id", "index").rows())
        taken_out = [index[b] for b in rows.filter(pl.col("is_scheduled_out"))["branch_id"] if b in index]
        out.append({"hour": snap["hour"], "branches_put_in_service": network.n_branches - net.n_branches, "branches_not_placed": not_placed,
                    "branches_taken_out": len(taken_out), "as_posted": quantiles(residual(net, DcSystem(net)), 3, within=(0.05, 1.0)),
                    "as_scheduled_later": quantiles(residual(network, DcSystem(network).outaged(taken_out)), 3, within=(0.05, 1.0))})
    return out


def summary_line(day: date, result: dict | None) -> str:
    """One log line: the posting the day's models follow and, for each later posting of the day before that changed a
    branch-hour, what it changed and the points beyond five cents and beyond a dollar in the hours with changes, as posted and as scheduled then."""
    if result is None:
        return f"outage schedule check {day}: no model, or no posting of the outage report from the two days before"
    followed = next(p for p in result["postings"] if p["posted_at"] == result["followed_posting"])
    line = (f"outage schedule check {day}: {len(result['postings'])} postings; the models follow the posting of {followed['posted_at']:%m-%d %H:%M} "
            f"({followed['posted_in_service_scheduled_out']} branch-hours posted in service and scheduled out, {followed['posted_out_not_scheduled']} posted out and not scheduled)")
    beyond = lambda later, label, within: sum(h[label]["n"] - h[label][within] for h in later["prices"])
    return line + "".join(
        f"; by {later['posted_at']:%m-%d %H:%M}, {later['branch_hours_no_longer_scheduled_out']} branch-hours no longer scheduled out and "
        f"{later['branch_hours_newly_scheduled_out']} newly, {len(later['prices'])} hours with a posted state changed: points beyond 5 cents "
        f"{beyond(later, 'as_posted', 'within_0.05')} as posted and {beyond(later, 'as_scheduled_later', 'within_0.05')} as scheduled then, "
        f"beyond $1 {beyond(later, 'as_posted', 'within_1.0')} and {beyond(later, 'as_scheduled_later', 'within_1.0')}"
        for later in result["later_postings_of_the_day_before"] if later["branches"])
