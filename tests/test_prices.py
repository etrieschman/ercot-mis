"""The price rule on the triangle of test_shift_factors: a settlement point ERCOT's contingency rows remove."""

from dataclasses import replace

import numpy as np
import polars as pl

from ercot_mis.checks import weight_matrix
from ercot_mis.checks.binding import listed_points, resolve, topology
from ercot_mis.checks.prices import congestion
from ercot_mis.out.network import build_network
from ercot_mis.out.shift_factors import DcSystem

from test_shift_factors import _core

# Triangle 1-2-3 with node 4 hanging off node 3; bus 1 is the slack. One resource node on each of buses 2, 3 and 4.


def _network():
    node = pl.DataFrame({"node_number": [1, 2, 3, 4], "raw_name": ["S1", "S2", "S3", "S4"], "substation": ["S1", "S2", "S3", "S4"], "kv": [138.0] * 4, "node_type": [3, 1, 1, 1],
                         "is_tie_member": [False] * 4, "bus_key": ["N1", "N2", "N3", "N4"]})
    branch = pl.DataFrame({"branch_id": ["A", "B", "C", "D"], "kind": ["line"] * 4, "from_node": [1, 2, 1, 3], "to_node": [2, 3, 3, 4],
                           "is_in_service": [True] * 4, "is_tie": [False] * 4, "x_pu": [0.1] * 4, "tap_ratio": [None] * 4,
                           "is_monitored": [True] * 4, "is_secured": [True] * 4}, schema_overrides={"tap_ratio": pl.Float64})
    rating = pl.DataFrame({"branch_id": ["A"], "rating_source": ["psse_raw"], "time_of_use": [None], "base_mw": [100.0], "emergency_mw": [110.0]},
                          schema_overrides={"time_of_use": pl.String})
    core = _core(node, branch, rating)
    # Contingency K removes branch C; ERCOT's rows remove RN_3 under it and name RN_4 in a split-bus row. P names RN_2 and no branch.
    outage = pl.DataFrame({"contingency_id": ["K", "K", "K", "P"], "element_kind": ["branch", "settlement_point", "settlement_point", "settlement_point"],
                           "operation": ["outage", "outage", "split_bus", "outage"], "branch_id": ["C", None, None, None], "is_resolved": [True] * 4,
                           "split_end": [None] * 4, "settlement_point_id": [None, "RN_3", "RN_4", "RN_2"]}, schema_overrides={"split_end": pl.String})
    points = pl.DataFrame({"settlement_point_id": ["RN_2", "RN_3", "RN_4"], "kind": ["resource_node"] * 3})
    point_buses = pl.DataFrame({"settlement_point_id": ["RN_2", "RN_3", "RN_4"], "bus_key": ["N2", "N3", "N4"], "weight": [1.0] * 3, "is_resolved": [True] * 3})
    core = replace(core, contingency=pl.DataFrame({"contingency_id": ["K", "P"], "has_split_bus": [True, False]}), contingency_outage=outage,
                   settlement_point=points, settlement_point_bus=point_buses)
    return build_network("dam:2030-01-01:he01:r1", core)


def _congestion(net, contingency: str):
    system = DcSystem(net)
    resolved = resolve([("A", contingency, 10.0, 100.0, 100.0, None)], topology(net), system, {}, lambda direction, f, t: 1.0)
    return resolved, congestion(resolved, net, *weight_matrix(net))


def test_the_points_ercot_rows_name_travel_with_the_contingency_by_operation():
    net = _network()
    assert listed_points(net, "outage") == {"K": {"RN_3"}, "P": {"RN_2"}} and listed_points(net, "split_bus") == {"K": {"RN_4"}}
    assert net.dropped_contingencies["contingency_id"].to_list() == ["P"]  # no branch row, so no topology of its own (RAT-10)


def test_a_point_an_outage_row_names_takes_no_term_from_a_row_binding_under_that_contingency():
    resolved, c = _congestion(_network(), "K")
    assert resolved.bindings[0].outcome == "used_contingency"
    # Without C every injection returns to the slack over A, so each bus has a shift factor of -1 on A: a term of -10 at RN_2 and RN_4.
    assert np.allclose(c.per_constraint, [-10.0, 0.0, -10.0]) and np.allclose(c.plain, [-10.0, 0.0, -10.0])
    assert np.allclose(c.removed, [0.0, -10.0, 0.0]) and c.is_removed.tolist() == [False, True, False]
    assert c.has_split_row.tolist() == [False, False, True]  # named in a split-bus row: counted, not applied (NAM-09)
    assert c.largest_row.tolist() == ["used_contingency", "none", "used_contingency"]


def test_a_row_binding_under_another_contingency_or_in_the_base_case_keeps_the_point():
    resolved, c = _congestion(_network(), "")
    assert resolved.bindings[0].outcome == "used_base_case"
    assert np.allclose(c.per_constraint, [-20 / 3, -10 / 3, -10 / 3]) and not c.is_removed.any()
    # P has no branch row, so the row is priced on the base case (RAT-10); its own settlement point row still removes RN_2.
    resolved, c = _congestion(_network(), "P")
    assert resolved.bindings[0].outcome == "used_non_topological_contingency"
    assert np.allclose(c.per_constraint, [0.0, -10 / 3, -10 / 3]) and c.is_removed.tolist() == [True, False, False]
