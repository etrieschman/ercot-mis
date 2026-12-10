import polars as pl

from ercot_mis.checks.service_state import changing_branches, end_buses


def branches(rows) -> pl.DataFrame:
    return pl.DataFrame(rows, schema=["branch_id", "from_index", "to_index"], orient="row")


def test_changing_branches_are_those_in_some_hours_and_not_all():
    in_network = {1: {"a", "b"}, 2: {"a", "b", "c"}, 3: {"a", "c"}}
    assert changing_branches(in_network) == {"b": [1, 2], "c": [2, 3]}


def test_an_absent_branch_attaches_where_its_neighbours_meet_in_this_hour():
    # The donor hour numbers its buses differently: the line x runs between the bus where a and b meet and the bus where c and d meet.
    donor = branches([("x", 0, 1), ("a", 0, 2), ("b", 3, 0), ("c", 1, 4), ("d", 1, 5)])
    here = branches([("a", 7, 8), ("b", 9, 7), ("c", 6, 4), ("d", 6, 5)])
    assert end_buses("x", donor, here) == (7, 6)


def test_an_absent_branch_with_no_neighbour_at_an_end_or_both_ends_on_one_bus_is_not_placed():
    donor = branches([("x", 0, 1), ("a", 0, 2), ("c", 1, 4)])
    assert end_buses("x", donor, branches([("a", 7, 8)])) is None  # nothing meets the to end here
    assert end_buses("x", donor, branches([("a", 7, 8), ("c", 7, 4)])) is None  # both ends meet on bus 7
