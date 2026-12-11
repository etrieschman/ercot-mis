"""The Consolidated Transmission Outage Report (NP3-157-CD): one posting is the whole Outage Scheduler.

Each document is a zip with one CSV: a row per outage and piece of equipment, with its status,
its planned and actual start and end, when it was submitted and the equipment it takes out.
ERCOT's timestamps stay text, as Central wall-clock time; numbers are cast
(docs/datasets/transmission-outages.md).
"""

from __future__ import annotations

import pyarrow as pa

from .columns import Column, F, I, Member, classify_csv, parse_csv

VERSION = 1

TABLES: dict[str, tuple[Column, ...]] = {
    "transmission_outages": (
        Column("OutageIdentifier"), Column("PlannedStartDate"), Column("PlannedEndDate"), Column("ActualStartDate"), Column("ActualEndDate"),
        Column("PlannedVsActualStartDeviation", F), Column("PlannedVsActualEndDeviation", F),
        Column("BreakerSwitchNormalStatus"), Column("BreakerSwitchOutageStatus"), Column("OutageStatus"),
        Column("RequestorOrgName"), Column("RequestorLongName"), Column("EquipmentType"), Column("EquipmentName"),
        Column("EquipmentFromStationName"), Column("EquipmentToStationName"), Column("NatureOfWork"), Column("VoltageLevel", F),
        Column("SubmitTime"), Column("OutageType"), Column("GroupLabel"), Column("TEID", I), Column("RestorationTime", I),
        Column("ReasonForCancellation"), Column("CancellationDate"),
        Column("HIOFlag", name="hio_flag"), Column("G90Flag", name="g90_flag"), Column("EAPFlag", name="eap_flag")),
}


classify_member = classify_csv


def parse_member(member: Member, data: bytes) -> dict[str, pa.Table]:
    return parse_csv(data, TABLES, "transmission outages")
