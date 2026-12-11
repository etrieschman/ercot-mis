from datetime import datetime, timezone

import polars as pl

from ercot_mis.checks.outage_schedule import branch_key, scheduled_out

# Central standard time is six hours behind UTC: hour ending 9 of 2030-01-02 starts at 14:00 UTC.
HOURS = pl.DataFrame({"hour": [9, 10], "start": [datetime(2030, 1, 2, 14, tzinfo=timezone.utc), datetime(2030, 1, 2, 15, tzinfo=timezone.utc)]}).with_columns(
    (pl.col("start") + pl.duration(hours=1)).alias("end"))


def outage(status="Apprv", kind="LN", name="100_A", start="01/02/2030 08:00:00", end="01/02/2030 10:00:00", actual_end=None) -> dict:
    return {"outage_status": status, "equipment_type": kind, "equipment_name": name, "equipment_from_station_name": "SUB_A",
            "planned_start_date": start, "planned_end_date": end, "actual_end_date": actual_end}


def taken_out(*rows) -> list[tuple]:
    frame = pl.DataFrame(list(rows), schema_overrides={"actual_end_date": pl.String})
    return sorted(scheduled_out(frame, HOURS).rows())


def test_an_approved_outage_takes_out_the_hours_its_planned_window_covers_whole():
    assert taken_out(outage()) == [("100A", 9), ("100A", 10)]
    assert taken_out(outage(end="01/02/2030 09:30:00")) == [("100A", 9)]  # hour ending 10 is covered only in part
    assert taken_out(outage(status="Accpt")) == [("100A", 9), ("100A", 10)]


def test_an_outage_that_ended_before_the_hour_or_is_not_approved_takes_nothing_out():
    assert taken_out(outage(actual_end="01/02/2030 09:00:00")) == [("100A", 9)]
    assert taken_out(outage(status="Cancl"), outage(status="RatE"), outage(status="Withd"), outage(status="Rejct")) == []
    assert taken_out(outage(kind="CB")) == []  # a breaker is not a DAM branch


def test_a_transformer_is_keyed_by_its_substation_and_name_and_a_line_by_its_name():
    rows = pl.DataFrame([outage(kind="XF", name="T1"), outage(kind="LN", name="100_A"), outage(kind="SC", name="CAP_1")])
    assert rows.select(branch_key())["equipment_from_station_name"].to_list() == ["SUBAT1", "100A", "CAP1"]
