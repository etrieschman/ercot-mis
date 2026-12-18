"""The price identity (PRC-01): do the shift factors rebuild ERCOT's DAM settlement point prices?

The DAM has no loss term, so at every bus the price is the system price minus, over the binding
rows, the shadow price times the shift factor. ERCOT publishes the binding rows (NP4-191-CD), the
settlement point prices (NP4-190-CD) and the system price (NP4-523-CD). For one DAM hour this
check rebuilds every settlement point's price and reports the residual; a row the network cannot
apply lowers ``share_of_shadow_price_used``. A settlement point ERCOT's contingency rows remove
takes no term from a row binding under that contingency (NAM-07). The flow check tests the limits.
"""

from __future__ import annotations

from datetime import date
from typing import NamedTuple

import numpy as np
import polars as pl
from scipy import sparse

from ..out.shift_factors import DcSystem
from . import delivery_days, histogram, modelled_days, quantiles, weight_matrix, write_report
from .binding import hour_rows, listed_points, resolve_dam, sensitivity, tally

RESIDUAL_BINS = [-1e9, -20, -10, -5, -2, -1, -0.1, 0.1, 1, 2, 5, 10, 20, 1e9]


class Congestion(NamedTuple):
    """What the binding rows add to the prices, and how each row was applied."""

    per_constraint: np.ndarray  # the congestion term per settlement point, weights renormalized per constraint (PRC-03)
    plain: np.ndarray  # the same with plain weights, cut-off buses at zero
    removed: np.ndarray  # per settlement point: the term ERCOT's outage rows took out of ``per_constraint`` (NAM-07)
    is_removed: np.ndarray  # per settlement point: an outage row of a binding contingency names it
    has_split_row: np.ndarray  # per settlement point: a split-bus row of a binding contingency names it; not applied (NAM-09)
    cut_off_mu: np.ndarray  # per bus: the shadow price of the rows whose contingency cuts it off
    largest_row: np.ndarray  # per settlement point: the outcome of the row whose term is largest there, "none" where no row reaches it
    rows_by_flags: dict[str, int]  # binding branches by their secured, monitored and limited flags (RAT-09)
    cut_lists: dict[str, int]  # the settlement points our solve cuts off against the ones ERCOT's outage rows name (NAM-07)


def check_hour(session, snapshot_id: str) -> dict | None:
    """The price identity for one DAM hour (PRC-01): ERCOT's price at each settlement point against the system price minus our
    congestion term. None when the hour's prices are not archived."""
    snap = session.snapshot(snapshot_id)
    start_utc = snap["interval_start_utc"]
    shadow = hour_rows(session, "dam_shadow_prices", start_utc)
    prices = hour_rows(session, "dam_settlement_point_prices", start_utc)
    if shadow.is_empty() or prices.is_empty():
        return None
    lam = hour_rows(session, "dam_system_lambda", start_utc)
    system_price = float(lam["system_lambda"][0]) if lam.height else None
    net = session.network(snapshot_id)
    system = DcSystem(net)
    resolved = resolve_dam(session, snapshot_id, net, system, shadow)
    W, points_frame = weight_matrix(net)
    c = congestion(resolved, net, W, points_frame)

    points = (prices.select(pl.col("settlement_point").alias("settlement_point_id"), pl.col("settlement_point_price").alias("price"))
              .join(points_frame.with_columns(pl.Series("c", c.per_constraint), pl.Series("c_plain", c.plain), pl.Series("removed", c.removed),
                                              pl.Series("is_removed", c.is_removed), pl.Series("has_split_row", c.has_split_row),
                                              pl.Series("largest_row", c.largest_row, dtype=pl.String)), on="settlement_point_id")
              .join(net.settlement_points.select("settlement_point_id", "kind", "weight_dropped"), on="settlement_point_id"))
    observed = points["price"].to_numpy()
    # The published system price (NP4-523-CD) is the offset; the median of the fitted prices stands in when it is not archived.
    fitted = observed + points["c"].to_numpy()
    residual = fitted - (system_price if system_price is not None else np.median(fitted))
    resid = np.abs(residual)
    fitted_plain = observed + points["c_plain"].to_numpy()
    plain = np.abs(fitted_plain - (system_price if system_price is not None else np.median(fitted_plain)))

    result = {"snapshot_id": snapshot_id, "binding_rows": shadow.height, **tally(resolved.bindings), "contingencies_solved": len(resolved.systems),
              "max_nodes_islanded_by_a_contingency": max((s.n_islanded for s in resolved.systems.values()), default=0),
              "priced_points_published": prices.height, "points_compared": points.height,
              "price_spread_published": round(float(observed.max() - observed.min()), 2),
              "residual": quantiles(residual, 3, within=(0.01, 1.0))}
    result["residual_when_every_row_applied"] = result["residual"] if result["share_of_shadow_price_used"] == 1.0 else None
    result["binding_rows_by_limit_flags"] = dict(sorted(c.rows_by_flags.items()))
    result["system_price"] = {"source": "published" if system_price is not None else "fitted_median",
                              "fitted_median_minus_published": round(float(np.median(fitted) - system_price), 3) if system_price is not None else None}
    result["residual_histogram"] = histogram(residual, RESIDUAL_BINS)
    result["residual_by_kind"] = _by_kind(points, resid)
    # Which kind of row moves each point's price most, over every point and over the points that miss: a kind
    # that is rare among all points and common among the misses is where the residual comes from.
    largest_row = points["largest_row"].to_numpy()
    result["points_by_largest_row"] = {label: {str(k): int(n) for k, n in zip(*np.unique(largest_row[mask], return_counts=True))}
                                       for label, mask in (("all", resid >= 0), ("residual_beyond_1", resid > 1), ("residual_beyond_5", resid > 5))}
    result["logical_resource_nodes"] = _trains(session, snapshot_id, points, resid)
    result.update(_cut_off_points(net, c.cut_off_mu, points, resid, plain))
    result["cut_off_under_binding_contingencies"] = c.cut_lists
    result["points_listed_under_binding_contingencies"] = _listed(points, residual)
    result["deenergized_in_base_case"] = _deenergized(session, start_utc, net, points, resid)
    result["electrically_similar_groups"] = _similar_groups(session, start_utc, prices)
    return result


def congestion(resolved, net, W: sparse.csr_matrix, points_frame: pl.DataFrame) -> Congestion:
    """Every applied row's shadow price times its shift factors, summed per settlement point, with and without the renormalization of PRC-03.

    A point an outage row of the row's contingency names takes no term from it: ERCOT's file removes the point, as a
    point with no bus left (NAM-07).
    """
    n_points = points_frame.height
    point_ids = points_frame["settlement_point_id"].to_list()
    index_of = {p: i for i, p in enumerate(point_ids)}
    outage_rows, split_rows = listed_points(net, "outage"), listed_points(net, "split_bus")
    per_constraint, plain, removed, cut_off_mu = np.zeros(n_points), np.zeros(n_points), np.zeros(n_points), np.zeros(net.n_buses)
    is_removed, has_split_row = np.zeros(n_points, bool), np.zeros(n_points, bool)
    largest, largest_row = np.zeros(n_points), np.full(n_points, "none", dtype=object)
    rows_by_flags: dict[str, int] = {}
    flags = net.branches.select("is_secured", "is_monitored", "is_limited").rows()
    cut_lists = {"binding_contingencies_compared": 0, "binding_contingencies_ercot_lists_none": 0, "agree": 0, "only_ours": 0, "only_ercot": 0}
    compared: set[str] = set()
    for row in resolved.bindings:
        if row.branch is not None:
            label = "secured={} monitored={} limited={}".format(*flags[row.branch])
            rows_by_flags[label] = rows_by_flags.get(label, 0) + 1
        if row.system is None:
            continue
        s = sensitivity(row)
        connected = row.system.connected[:net.n_buses] if row.outcome == "used_contingency_islanding" else None
        term, plain_term = _renormalized(W, connected) @ s, W @ s
        gone = [index_of[p] for p in outage_rows.get(row.contingency, ()) if p in index_of]
        removed[gone] += term[gone]
        term[gone] = plain_term[gone] = 0.0
        is_removed[gone] = True
        has_split_row[[index_of[p] for p in split_rows.get(row.contingency, ()) if p in index_of]] = True
        per_constraint += term
        above = np.abs(term) > largest
        largest[above], largest_row[above] = np.abs(term)[above], row.outcome
        plain += plain_term
        if connected is not None:
            cut_off_mu += row.shadow_price * ~connected
        if row.outcome.startswith("used_contingency") and row.contingency not in compared:
            compared.add(row.contingency)
            mask = connected if connected is not None else np.ones(net.n_buses, bool)
            ours = {point_ids[i] for i in np.flatnonzero(np.asarray((W @ sparse.diags(mask.astype(float))).sum(axis=1)).ravel() <= 0)}
            theirs = outage_rows.get(row.contingency)
            cut_lists["binding_contingencies_ercot_lists_none" if theirs is None else "binding_contingencies_compared"] += 1
            theirs = theirs or set()
            cut_lists["agree"] += len(ours & theirs)
            cut_lists["only_ours"] += len(ours - theirs)
            cut_lists["only_ercot"] += len(theirs - ours)
    return Congestion(per_constraint, plain, removed, is_removed, has_split_row, cut_off_mu, largest_row, rows_by_flags, cut_lists)


def _by_kind(points: pl.DataFrame, resid: np.ndarray) -> dict:
    """The absolute residual by settlement point kind."""
    by_kind = points.with_columns(pl.Series("r", resid)).group_by("kind").agg(
        pl.len().alias("n"), pl.col("r").median().round(3).alias("p50_abs"), pl.col("r").quantile(0.9).round(3).alias("p90_abs"),
        pl.col("r").max().round(2).alias("max_abs"), (pl.col("r") <= 1.0).sum().alias("within_1.00")).sort("kind")
    return {r.pop("kind"): r for r in by_kind.to_dicts()}


def _trains(session, snapshot_id: str, points: pl.DataFrame, resid: np.ndarray) -> dict:
    """SP-05: the residual at combined-cycle trains on one bus (no weights needed) and on several (an equal share per in-service unit)."""
    trains = session.core_rows("settlement_point", snapshot_id).filter(pl.col("type_text") == "Logical Resource Node").select("settlement_point_id", "n_buses")
    on_buses = points.select("settlement_point_id").with_row_index("i").join(trains, on="settlement_point_id")
    return {label: quantiles(resid[group["i"].to_numpy()], 3, within=(0.01,))
            for label, group in (("one_bus", on_buses.filter(pl.col("n_buses") == 1)), ("several_buses", on_buses.filter(pl.col("n_buses") > 1)))}


def _cut_off_points(net, cut_off_mu: np.ndarray, points: pl.DataFrame, resid: np.ndarray, plain: np.ndarray) -> dict:
    """Points with a bus some binding contingency cuts off, against the rest: the residual under PRC-03 and under plain weights."""
    weights = net.settlement_point_buses.select("settlement_point_id", "bus_index")
    cut = weights.with_columns(pl.Series("cut", cut_off_mu[weights["bus_index"].to_numpy()] > 0)).group_by("settlement_point_id").agg(pl.col("cut").any())
    is_cut = points.join(cut, on="settlement_point_id", how="left")["cut"].fill_null(False).to_numpy()
    out = {}
    for label, mask in (("points_cut_off_by_a_binding_contingency", is_cut), ("other_points", ~is_cut)):
        out[label] = {"n": int(mask.sum()), "p50_abs": round(float(np.median(resid[mask])), 3) if mask.any() else None,
                      "max_abs": round(float(resid[mask].max()), 2) if mask.any() else None, "beyond_5": int((resid[mask] > 5).sum()),
                      "p50_abs_plain_weights": round(float(np.median(plain[mask])), 3) if mask.any() else None,
                      "max_abs_plain_weights": round(float(plain[mask].max()), 2) if mask.any() else None}
    return out


def _listed(points: pl.DataFrame, residual: np.ndarray) -> dict:
    """NAM-07: the residual at the points ERCOT's settlement point rows name under a binding contingency. An outage row is applied,
    and the residual without it is alongside; a split-bus row is not applied (NAM-09)."""
    removed, split = points["is_removed"].to_numpy(), points["has_split_row"].to_numpy()
    beyond = lambda r, mask: {f"beyond_{k}": int((np.abs(r[mask]) > k).sum()) for k in (1, 5)}
    return {"outage_rows": {"points": int(removed.sum()), "applied": beyond(residual, removed), "not_applied": beyond(residual + points["removed"].to_numpy(), removed)},
            "split_bus_rows": {"points": int(split.sum()), "not_applied": beyond(residual, split)}}


def _deenergized(session, start_utc, net, points: pl.DataFrame, resid: np.ndarray) -> dict:
    """The settlement points ERCOT de-energized in the base case (NP4-200-CD) against the points our network has no bus for (NAM-07, TOP-05)."""
    dead = set(hour_rows(session, "dam_deenergized_settlement_points", start_utc)["settlement_point"])
    ours_dead = set(net.settlement_points.filter(pl.col("n_buses") == 0)["settlement_point_id"])
    in_points = points["settlement_point_id"].is_in(list(dead)).to_numpy()
    return {"published": len(dead), "among_points_compared": int(in_points.sum()), "ours_without_bus": len(ours_dead),
            "agree": len(dead & ours_dead), "only_ours": len(ours_dead - dead), "only_ercot": len(dead - ours_dead),
            "residual_p50_abs": round(float(np.median(resid[in_points])), 3) if in_points.any() else None}


def _similar_groups(session, start_utc, prices: pl.DataFrame) -> dict:
    """Electrically similar settlement points (NP4-158-SG) should share a published price."""
    groups = hour_rows(session, "dam_electrically_similar_settlement_points", start_utc).select("settlement_point", "group_index")
    spread = (prices.join(groups, on="settlement_point").group_by("group_index")
              .agg((pl.col("settlement_point_price").max() - pl.col("settlement_point_price").min()).alias("spread")))
    return {"groups_priced": spread.height, "groups_with_price_spread_over_1_cent": int((spread["spread"] > 0.01).sum()),
            "largest_spread": round(float(spread["spread"].max()), 2) if spread.height else None}


def _renormalized(W: sparse.csr_matrix, connected: np.ndarray | None) -> sparse.csr_matrix:
    """PRC-03: under a contingency that cuts buses off, a point's weights over the buses still connected, summing to one again.

    Protocols 4.6.1.2 and 3.5.2 make the distribution factors per constraint, over energized buses;
    a point with no bus left has no sensitivity to that constraint.
    """
    if connected is None or connected.all():
        return W
    Wc = W @ sparse.diags(connected.astype(float))
    kept = np.asarray(Wc.sum(axis=1)).ravel()
    return sparse.diags(np.divide(1.0, kept, out=np.zeros_like(kept), where=kept > 0)) @ Wc


def days_with_prices(session) -> list[date]:
    """Operating days with both a DAM model and archived shadow prices, oldest first."""
    return sorted(delivery_days(session.raw("dam_shadow_prices")) & modelled_days(session))


def run(session, day: date) -> list[dict]:
    """Every hour of one day; writes ``data/reports/prices/<snapshot>.json`` per hour with prices."""
    results = [r for sid in session.hour_ids(day) if (r := check_hour(session, sid)) is not None]
    for r in results:
        write_report(session, "prices", r["snapshot_id"], r)
    return results


def summary_line(day: date, results: list[dict]) -> str:
    """One log line for a day: the residual's typical, tail and worst values at the worst hour."""
    if not results:
        return f"price check {day}: no hours with prices and a model"
    best = [r["residual"] for r in results]
    gtc_hours = sum(1 for r in results if any(k.startswith("used_gtc") for k in r["rows_by_outcome"]))
    skipped = [r["share_of_shadow_price_used"] for r in results if (r["share_of_shadow_price_used"] or 1.0) < 1.0]
    sources = "/".join(sorted({r["system_price"]["source"] for r in results}))
    note = f", {len(skipped)} hours with shadow price not applied (least share {min(skipped):.2f})" if skipped else ""
    return (f"price check {day}: {len(results)} hours, p50 {max(b['p50_abs'] for b in best):.2f}, p99 {max(b['p99_abs'] for b in best):.2f}, "
            f"max {max(b['max_abs'] for b in best):.2f} $/MWh (worst hour), {gtc_hours} hours with a binding GTC, system price {sources}{note}")
