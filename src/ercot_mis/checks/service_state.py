"""The posted service state against what cleared (TOP-03): did the DAM clear on the branch states its hourly models post?

ERCOT posts one model per hour, so a branch on outage for part of a day is in some of the day's networks and out of the
others. For one hour this check rebuilds the price identity (``checks/prices.py``) once per such branch, with that branch's
state in the hour changed to its other state, and reports the residual as posted and under each change. Where one change
closes the identity at every settlement point, the DAM cleared with that branch in the other state. The check changes no
network: prices are a diagnostic here, never a source of the model.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import date

import numpy as np
import polars as pl

from ..out.network import Network
from ..out.shift_factors import DcSystem
from . import quantiles, weight_matrix, write_report
from .binding import hour_rows, resolve_dam
from .prices import congestion


def changing_branches(in_network: dict[int, set[str]]) -> dict[str, list[int]]:
    """The branches in some of a day's hourly networks and not in all: each with the hours it is in."""
    always = set.intersection(*in_network.values())
    return {b: sorted(h for h, ids in in_network.items() if b in ids) for b in sorted(set().union(*in_network.values()) - always)}


def end_buses(branch_id: str, donor: pl.DataFrame, branches: pl.DataFrame) -> tuple[int, int] | None:
    """Where a branch absent from ``branches`` would attach: for each end, the bus index at which most of the branches that
    share that end in ``donor`` (an hour's branches that has it) meet in ``branches``. None when an end has no such branch
    or both ends fall on one bus. DAM bus numbers change from hour to hour, so the ends are found through the neighbours."""
    here = {b: (f, t) for b, f, t in branches.select("branch_id", "from_index", "to_index").rows()}
    row = donor.row(by_predicate=pl.col("branch_id") == branch_id, named=True)
    ends = []
    for end in (row["from_index"], row["to_index"]):
        votes: dict[int, int] = {}
        for other, f, t in donor.select("branch_id", "from_index", "to_index").rows():
            if other != branch_id and other in here:
                for donor_end, index in ((f, here[other][0]), (t, here[other][1])):
                    if donor_end == end:
                        votes[index] = votes.get(index, 0) + 1
        if not votes:
            return None
        ends.append(max(votes, key=votes.get))
    return (ends[0], ends[1]) if ends[0] != ends[1] else None


def put_in(net: Network, donor: Network, branch_id: str) -> Network | None:
    """``net`` with a branch of ``donor`` added between the buses :func:`end_buses` finds; None when they are not found."""
    ends = end_buses(branch_id, donor.branches, net.branches)
    if ends is None:
        return None
    row = donor.branches.row(by_predicate=pl.col("branch_id") == branch_id, named=True)
    row |= {"index": net.n_branches, "from_index": ends[0], "to_index": ends[1],
            "from_bus_id": net.buses["bus_id"][ends[0]], "to_bus_id": net.buses["bus_id"][ends[1]]}
    return replace(net, branches=pl.concat([net.branches, pl.DataFrame([row], schema=net.branches.schema)]))


def residual_on(session, snapshot_id: str, net: Network) -> Callable[[Network, DcSystem], np.ndarray] | None:
    """One hour's price residual per settlement point (``checks/prices.py``), as a function of the network and base-case
    solve it is rebuilt on: ``net`` itself, or ``net`` with branch states changed. None when the hour's prices or system
    price are not archived."""
    start_utc = session.snapshot(snapshot_id)["interval_start_utc"]
    shadow = hour_rows(session, "dam_shadow_prices", start_utc)
    prices = hour_rows(session, "dam_settlement_point_prices", start_utc)
    lam = hour_rows(session, "dam_system_lambda", start_utc)
    if shadow.is_empty() or prices.is_empty() or lam.is_empty():
        return None
    W, points_frame = weight_matrix(net)
    observed = prices.select(pl.col("settlement_point").alias("settlement_point_id"), pl.col("settlement_point_price").alias("price"))

    def residual(network: Network, system: DcSystem) -> np.ndarray:
        term = congestion(resolve_dam(session, snapshot_id, network, system, shadow), network, W, points_frame, {}).per_constraint
        points = observed.join(points_frame.with_columns(pl.Series("term", term)), on="settlement_point_id")
        return points["price"].to_numpy() + points["term"].to_numpy() - float(lam["system_lambda"][0])

    return residual


def check_hour(session, snapshot_id: str, nets: dict[int, Network]) -> dict | None:
    """One hour of a day whose hourly networks are ``nets``: the price residual as posted and under each change of one
    branch's state. None when the hour's prices or system price are not archived."""
    snap = session.snapshot(snapshot_id)
    net = nets[snap["hour"]]
    residual = residual_on(session, snapshot_id, net)
    if residual is None:
        return None
    index = dict(net.branches.select("branch_id", "index").rows())
    changing = changing_branches({hour: set(n.branches["branch_id"]) for hour, n in nets.items()})
    changes = []
    for branch_id, hours in changing.items():
        if branch_id in index:
            change, described, changed, system = "taken_out_of_service", net, net, DcSystem(net).outaged([index[branch_id]])
        else:
            change, described = "put_in_service", nets[min(hours, key=lambda hour: abs(hour - snap["hour"]))]
            changed = put_in(net, described, branch_id)
            system = DcSystem(changed) if changed is not None else None
        if system is None:
            continue
        row = described.branches.row(by_predicate=pl.col("branch_id") == branch_id, named=True)
        changes.append({"branch_id": branch_id, "change": change, "kind": row["kind"], "kv": described.buses["kv"][row["from_index"]],
                        "hours_in_service": hours, "residual": quantiles(residual(changed, system), 3, within=(0.05, 1.0))})
    return {"snapshot_id": snapshot_id, "branches_changing_state": len(changing), "changes_tried": len(changes),
            "as_posted": quantiles(residual(net, DcSystem(net)), 3, within=(0.05, 1.0)),
            "changes": sorted(changes, key=lambda c: -c["residual"]["within_1.0"])}


def run(session, day: date, hour: int | None = None) -> dict | None:
    """One hour of ``day``: ``hour``, or the hour whose median settlement point misses most in the price check's reports
    (run ``prices`` first). Writes ``data/reports/service_state/<snapshot>.json``."""
    ids = {session.snapshot(sid)["hour"]: sid for sid in session.hour_ids(day)}
    if hour is None:
        reports = {h: session.data_dir / "reports" / "prices" / f"{sid.replace(':', '-')}.json" for h, sid in ids.items()}
        offsets = {h: json.loads(path.read_text())["system_price"]["fitted_median_minus_published"] for h, path in reports.items() if path.exists()}
        offsets = {h: abs(offset) for h, offset in offsets.items() if offset is not None}
        if not offsets:
            return None
        hour = max(offsets, key=offsets.get)
    result = check_hour(session, ids[hour], {h: session.network(sid) for h, sid in ids.items()})
    if result is not None:
        write_report(session, "service_state", result["snapshot_id"], result)
    return result


def summary_line(day: date, result: dict | None) -> str:
    """One log line: the points beyond a dollar as posted and under the single change that leaves fewest."""
    if result is None:
        return f"service state check {day}: no hour with prices, a system price and a price report"
    posted = result["as_posted"]
    line = (f"service state check {result['snapshot_id']}: {result['branches_changing_state']} branches change state within the day, "
            f"{result['changes_tried']} tried; as posted {posted['n'] - posted['within_1.0']} of {posted['n']} points beyond $1 (p50 {posted['p50_abs']:.2f})")
    if not result["changes"]:
        return line
    best = result["changes"][0]
    return (f"{line}; best single change ({best['change']}, {best['kv']:.0f} kV {best['kind']}, posted in service in {len(best['hours_in_service'])} hours): "
            f"{best['residual']['n'] - best['residual']['within_1.0']} beyond $1 (p50 {best['residual']['p50_abs']:.2f})")
