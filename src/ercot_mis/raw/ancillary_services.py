"""Ancillary service reports from the Public API archive, one table per product.

Each document is a zip with one CSV, and the header picks the table: ``as_demand_curves``
(NP4-212-CD: a curve per delivery hour and product, as numbered points of quantity and
price), ``dam_as_plan`` (NP4-33-CD: the quantity ERCOT plans to procure), ``dam_as_prices``
(NP4-188-CD: the DAM's clearing price for capacity) and ``dam_as_sold`` (NP4-532-CD: the
quantity the DAM sold, by sub-type). ERCOT's ``delivery_date``, ``hour_ending`` and its
``dst_flag`` or ``repeated_hour_flag`` stay text; numbers are cast
(docs/datasets/ancillary-services.md).
"""

from __future__ import annotations

import pyarrow as pa

from .columns import Column, F, I, Member, classify_csv, parse_csv

VERSION = 1

_TIME = (Column("DeliveryDate"), Column("HourEnding"))
_DST = Column("DSTFlag", name="dst_flag")
_AS_TYPE = Column("ASType", name="as_type")
TABLES: dict[str, tuple[Column, ...]] = {
    "as_demand_curves": (*_TIME, _AS_TYPE, Column("DemandCurvePoint", I), Column("Quantity", F), Column("Price", F), Column("RepeatedHourFlag")),
    "dam_as_plan": (*_TIME, Column("AncillaryType"), Column("Quantity", F), _DST),
    "dam_as_prices": (*_TIME, Column("AncillaryType"), Column("MCPC", F), _DST),
    "dam_as_sold": (*_TIME, _AS_TYPE, Column("Quantity", F), Column("RepeatedHourFlag")),
}


classify_member = classify_csv


def parse_member(member: Member, data: bytes) -> dict[str, pa.Table]:
    return parse_csv(data, TABLES, "ancillary services")
