"""The flow check: the DAM's awards pushed through the network against the flows ERCOT reports (FLW-01, FLW-02).

For one DAM hour, the net injection per settlement point (``session.injections``, INJ-01) is spread
onto buses by the network's settlement point weights and solved as DC flows, in the base case and
under each binding contingency, without the awards at the settlement points ERCOT's rows remove
under it (NAM-07). The report holds our flow at every binding row of NP4-191-CD against ERCOT's,
the base-case loading of every enforced branch against its limit, and the MW the network could not
place or the slack absorbed.
"""

from __future__ import annotations

from datetime import date

import numpy as np
import polars as pl

from ..out.network import Network
from ..out.shift_factors import DcSystem
from . import delivery_days, histogram, modelled_days, quantiles, write_report
from .binding import hour_rows, listed_points, resolve_dam

LOADING_BINS = [0.0, 0.5, 0.9, 1.0, 1.05, 1.2, np.inf]  # loading is rounded to 6 decimals first: a branch at its limit stays at it


def check_hour(session, snapshot_id: str, q_day: pl.DataFrame) -> dict | None:
    """The flow check for one DAM hour, given the day's injections; None when the hour has no awards."""
    snap = session.snapshot(snapshot_id)
    q = q_day.filter(pl.col("interval_start_utc") == snap["interval_start_utc"])
    if q.is_empty():
        return None
    net = session.network(snapshot_id)
    system = DcSystem(net)
    x, placement = bus_injections(net, q)
    base = system.flows(x)
    result = {"snapshot_id": snapshot_id, "injections": placement, "buses": net.n_buses, "branches": net.n_branches}

    limited = net.branches.filter(pl.col("is_limited") & (pl.col("base_limit_mw") > 0))
    j, limit = limited["index"].to_numpy(), limited["base_limit_mw"].to_numpy()
    loading = np.round(np.abs(base[j]) / limit, 6)
    result["base_case_limits"] = {"branches_limited": int(j.size), "loading_histogram": histogram(loading, LOADING_BINS),
                                  "above_limit": int((loading > 1).sum()), "max_loading": round(float(loading.max()), 3) if j.size else None,
                                  "mw_above_limit_total": round(float(np.clip(np.abs(base[j]) - limit, 0, None).sum()), 1)}

    shadow = hour_rows(session, "dam_shadow_prices", snap["interval_start_utc"])
    if shadow.is_empty():
        result["binding_rows"] = None
        return result
    resolved = resolve_dam(session, snapshot_id, net, system, shadow)
    flows = {None: base}  # per contingency solved: the post-contingency flows
    outage_rows = listed_points(net, "outage")
    compared = []  # (ours, ERCOT's, limit, outcome)
    for row in resolved.bindings:
        if row.system is None or row.flow_mw is None:
            continue
        if row.gtc_members:
            ours = sum(factor * base[k] for k, factor in row.gtc_members)
        else:
            key = row.contingency if row.system is not system else None
            if key not in flows:
                # A settlement point ERCOT's rows remove under the contingency injects nothing; the slack absorbs its award (NAM-07).
                gone = outage_rows.get(key, ())
                flows[key] = row.system.flows(bus_injections(net, q.filter(~pl.col("settlement_point").is_in(list(gone))))[0] if gone else x)
            ours = row.sign * flows[key][row.branch]
        compared.append((float(ours), float(row.flow_mw), float(row.limit_mw) if row.limit_mw is not None else np.nan, row.outcome))

    outcome: dict[str, int] = {}
    for row in resolved.bindings:
        outcome[row.outcome] = outcome.get(row.outcome, 0) + 1
    ours, theirs, lim = (np.array([c[i] for c in compared]) for i in range(3))
    diff = ours - theirs
    with np.errstate(invalid="ignore", divide="ignore"):
        ours_loading = np.round(np.abs(ours) / np.abs(lim), 6)
    result["binding_rows"] = {
        "rows": shadow.height, "rows_by_outcome": dict(sorted(outcome.items())), "rows_compared": len(compared),
        "contingencies_solved": len(resolved.systems), "ours_minus_ercot_mw": quantiles(diff, 1),
        "within_1_mw": int((np.abs(diff) <= 1).sum()), "within_5_percent_of_limit": int((np.abs(diff) <= 0.05 * np.abs(lim)).sum()),
        "ours_opposite_sign": int((np.sign(ours) != np.sign(theirs)).sum()),
        "ours_loading_histogram": histogram(ours_loading[np.isfinite(ours_loading)], LOADING_BINS) if compared else None,
        "ercot_value_over_limit_max": round(float(np.nanmax(np.abs(theirs) / np.abs(lim))), 3) if compared else None,
        "by_outcome": {w: quantiles(np.array([o - t for o, t, _, why in compared if why == w]), 1) for w in sorted({c[3] for c in compared})},
    }
    return result


def bus_injections(net: Network, q: pl.DataFrame) -> tuple[np.ndarray, dict]:
    """``q`` per settlement point spread onto the network's buses, and a summary of what could not be placed (FLW-01)."""
    kinds = [c for c in q.columns if c not in ("interval_start_utc", "delivery_date", "hour_ending", "settlement_point", "net_mw")]
    rows = (q.join(net.settlement_points.select(pl.col("settlement_point_id").alias("settlement_point"), "kind", "n_buses"), on="settlement_point", how="left")
            .with_columns(pl.col("kind").fill_null("not_in_model"), pl.col("n_buses").fill_null(0)))
    placed, unplaced = rows.filter(pl.col("n_buses") > 0), rows.filter(pl.col("n_buses") == 0)
    spread = placed.select("settlement_point",
                           "net_mw").join(net.settlement_point_buses.rename({"settlement_point_id": "settlement_point"}), on="settlement_point")
    x = np.zeros(net.n_buses)
    np.add.at(x, spread["bus_index"].to_numpy(), (spread["net_mw"] * spread["weight"]).to_numpy())
    by_kind = unplaced.group_by("kind").agg(pl.len().alias("points"), pl.col("net_mw").sum().round(1).alias("net_mw"),
                                            pl.col("net_mw").abs().sum().round(1).alias("abs_mw")).sort("kind")
    return x, {
        "points_with_award": rows.height, "points_placed": placed.height, "points_unplaced": unplaced.height,
        "net_mw_all_points": round(float(rows["net_mw"].sum()), 1),
        "unplaced_net_mw": round(float(unplaced["net_mw"].sum()), 1), "unplaced_abs_mw": round(float(unplaced["net_mw"].abs().sum()), 1),
        "placed_abs_mw": round(float(placed["net_mw"].abs().sum()), 1),
        "unplaced_by_point_kind": {r.pop("kind"): r for r in by_kind.to_dicts()},
        "unplaced_by_award_kind": {k: round(float(unplaced[k].fill_null(0).sum()), 1) for k in kinds},
        "slack_mw": round(float(-x.sum()), 1),
    }


def days_with_flows(session) -> list[date]:
    """Operating days with both a DAM model and disclosure awards, oldest first."""
    return sorted(delivery_days(session.core("hourly_award")) & modelled_days(session))


def run(session, day: date) -> list[dict]:
    """Every hour of one day; writes ``data/reports/flows/<snapshot>.json`` per hour with awards."""
    q_day = session.injections(day)
    results = [r for sid in session.hour_ids(day) if (r := check_hour(session, sid, q_day)) is not None]
    for r in results:
        write_report(session, "flows", r["snapshot_id"], r)
    return results


def summary_line(day: date, results: list[dict]) -> str:
    """One log line for a day: binding-row flow error, base-case overloads and unplaced MW, each at its worst hour."""
    if not results:
        return f"flow check {day}: no hours with awards and a model"
    bind = [r["binding_rows"]["ours_minus_ercot_mw"] for r in results if r["binding_rows"] and r["binding_rows"]["ours_minus_ercot_mw"]]
    err = f"binding rows |ours - ERCOT| p50 {max(b['p50_abs'] for b in bind):.0f}, max {max(b['max_abs'] for b in bind):.0f} MW" if bind else "no binding rows compared"
    over = max(r["base_case_limits"]["above_limit"] for r in results)
    unplaced = max(r["injections"]["unplaced_abs_mw"] for r in results)
    slack = max(abs(r["injections"]["slack_mw"]) for r in results)
    return (f"flow check {day}: {len(results)} hours, {err}; up to {over} enforced branches above limit in the base case; "
            f"unplaced up to {unplaced:.0f} MW, slack up to {slack:.0f} MW (worst hour)")
