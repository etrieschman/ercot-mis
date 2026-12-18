"""``core.contingency`` and ``core.contingency_outage``: what each contingency of a snapshot removes.

One ``contingency`` row per name and one ``contingency_outage`` row per element it acts on,
resolved to core keys. CRR rows name a line or transformer by its ``branch_id``. DAM rows name a
branch (resolved by (from, to, ckt) in the hour), a load, a generator or a settlement point
(resolved to a ``bus_key`` by ``bus_number``), or a split-bus operation, which moves one end of
a branch to a new bus section; ``split_end`` says which end (NAM-09). A settlement point row
carries the point's name, ``settlement_point_id``: it is read from the ``SpCtg`` file, which
repeats the contingency file's settlement point rows and adds the name (NAM-07). A reference the
snapshot cannot resolve keeps null keys and ``is_resolved`` false; nothing is dropped. Details:
docs/datasets/dam-network-model.md and docs/datasets/crr-network-model.md.
"""

from __future__ import annotations

import polars as pl

from .branch import resolved

VERSION = 5

CONTINGENCY_COLUMNS = ("contingency_id", "n_outages", "n_unresolved", "has_split_bus")
OUTAGE_COLUMNS = ("contingency_id", "element_kind", "operation", "action", "branch_id", "bus_key",
                  "bus_number", "psse_id", "element_name", "is_resolved", "split_end", "settlement_point_id")

_CRR_KINDS = {"LINE": "line", "XFMR": "transformer", "TRANSFORMER": "transformer"}
_DAM_KINDS = {"BRANCH": "branch", "LOAD": "load", "GENERATOR": "generator", "SETTLEMENTPOINT": "settlement_point"}


def _summarize(outages: pl.DataFrame) -> pl.DataFrame:
    """One ``core.contingency`` row per contingency: outage count, unresolved count, whether it splits a bus."""
    return (outages.group_by("contingency_id").agg(
        pl.len().alias("n_outages"), (~pl.col("is_resolved")).sum().alias("n_unresolved"),
        (pl.col("operation") == "split_bus").any().alias("has_split_bus"))
        .select(CONTINGENCY_COLUMNS).sort("contingency_id"))


def crr_contingencies(branches: pl.DataFrame, raw: pl.DataFrame) -> tuple[pl.DataFrame, pl.DataFrame]:
    """``core.contingency`` and ``core.contingency_outage`` for one CRR month from ``crr_contingencies``."""
    outages = (raw.select(pl.col("contingency").alias("contingency_id"),
                          pl.col("device_type").str.to_uppercase().replace_strict(_CRR_KINDS, default="unknown").alias("element_kind"),
                          pl.lit("outage").alias("operation"), pl.col("action"),
                          pl.col("device_name").alias("branch_id"), pl.lit(None, pl.String).alias("bus_key"),
                          pl.lit(None, pl.Int64).alias("bus_number"), pl.lit(None, pl.String).alias("psse_id"),
                          pl.col("device_name").alias("element_name"), pl.lit(None, pl.String).alias("split_end"),
                          pl.lit(None, pl.String).alias("settlement_point_id"))
               .pipe(resolved, branches).select(OUTAGE_COLUMNS))
    return _summarize(outages), outages


def dam_contingencies(branches: pl.DataFrame, buses: pl.DataFrame, raw: pl.DataFrame, named: pl.DataFrame) -> tuple[pl.DataFrame, pl.DataFrame]:
    """``core.contingency`` and ``core.contingency_outage`` for one DAM hour from ``dam_contingencies``; ``buses`` is the hour's
    ``core.bus`` and ``named`` its ``dam_settlement_point_contingencies``, where the settlement point rows are read (NAM-07)."""
    kind = pl.col("equipment_type").str.to_uppercase().str.replace_all(r"[^A-Z]", "").replace_strict(_DAM_KINDS, default="unknown")
    raw = pl.concat([raw.filter(kind != "settlement_point"),
                     named.select("contingency_name", pl.lit("SettlementPoint").alias("equipment_type"), "contingency_operation",
                                  pl.col("psse_bus_number").alias("psse_gen_or_load_or_sp_bus_number"), "station_name_psse_bus_name", "settlement_point_name")],
                    how="diagonal_relaxed")
    # A row may name a branch in either direction; ``_reversed`` marks a row written against the RAW's from-to.
    keyed = branches.select(pl.col("from_bus_number").alias("psse_from_bus_number"), pl.col("to_bus_number").alias("psse_to_bus_number"),
                            pl.col("ckt").alias("_ckt"), "branch_id", pl.lit(False).alias("_reversed"))
    keyed = pl.concat([keyed, keyed.select(pl.col("psse_to_bus_number").alias("psse_from_bus_number"),
                                          pl.col("psse_from_bus_number").alias("psse_to_bus_number"), "_ckt", "branch_id",
                                          pl.lit(True).alias("_reversed"))]).unique(subset=["psse_from_bus_number", "psse_to_bus_number", "_ckt", "branch_id"], keep="first")
    bus_keys = buses.select("bus_number", "bus_key")
    number = lambda c: pl.col(c).cast(pl.String).str.strip_chars().cast(pl.Int64, strict=False)
    moves_from, moves_to = number("split_bus_psse_bus_number").is_null(), number("split_bus_psse_to_bus_number").is_null()
    frame = (raw.with_columns(kind.alias("element_kind"),
                              pl.when(pl.col("contingency_operation").str.to_uppercase().str.contains("SPLIT")).then(pl.lit("split_bus")).otherwise(pl.lit("outage")).alias("operation"),
                              pl.col("psse_ckt_id").str.strip_chars().alias("_ckt"),
                              pl.col("psse_gen_or_load_or_sp_bus_number").alias("bus_number"),
                              pl.col("psse_gen_or_load_id").str.strip_chars().alias("psse_id"))
             .join(keyed, on=["psse_from_bus_number", "psse_to_bus_number", "_ckt"], how="left")
             .join(bus_keys, on="bus_number", how="left"))
    outages = frame.select(
        pl.col("contingency_name").alias("contingency_id"), "element_kind", "operation", pl.lit(None, pl.String).alias("action"),
        pl.when(pl.col("element_kind") == "branch").then(pl.col("branch_id")).otherwise(None).alias("branch_id"),
        pl.when(pl.col("element_kind") != "branch").then(pl.col("bus_key")).otherwise(None).alias("bus_key"),
        "bus_number", "psse_id",
        pl.when(pl.col("element_kind") == "branch").then(pl.col("branch_id"))
          .otherwise(pl.coalesce(pl.col("station_name_psse_bus_name"), pl.col("psse_id"))).alias("element_name"),
        pl.when(pl.col("element_kind") == "branch").then(pl.col("branch_id").is_not_null())
          .otherwise(pl.col("bus_key").is_not_null()).alias("is_resolved"),
        # The end that moves, in the RAW branch's own from-to (NAM-09): a reversed row's "from" is the RAW's "to".
        pl.when((pl.col("operation") == "split_bus") & (pl.col("element_kind") == "branch") & (moves_from ^ moves_to))
          .then(pl.when(moves_from ^ pl.col("_reversed").fill_null(False)).then(pl.lit("from")).otherwise(pl.lit("to")))
          .otherwise(None).alias("split_end"),
        pl.col("settlement_point_name").alias("settlement_point_id"),
    ).select(OUTAGE_COLUMNS)
    return _summarize(outages), outages
