"""Every product the repo names: its channel, how long ERCOT keeps it, what is fetched, and what it costs to keep.

One row per product of ``archive/products.py``, written to ``data/reports/inventory/products.csv`` and printed.
The size of a document comes from the archive, or from the EWS listing where nothing is archived. A public
product with nothing archived is sampled: its recent postings are listed and the newest is downloaded to be
measured, and neither is kept. ``--offline`` skips ERCOT's catalogue and the samples.

    uv run python scripts/inventory.py
"""

import sys
from datetime import datetime, timedelta, timezone

import polars as pl

import ercot_mis as em
from ercot_mis.archive.fetch import wanted
from ercot_mis.archive.public_api import PublicApiError
from ercot_mis.raw.build import PARSERS

SAMPLE_DAYS = (2, 45)  # a first look, and a longer one for a weekly or monthly product
RECENT_DAYS = 60  # the posting rate is counted over this long, or since the first listed document if that is later
DAYS_PER_MONTH = 365.25 / 12


def keeps(spec) -> str:
    if not spec.is_fetched:
        return "nothing: listed only"
    if spec.kept_hours:
        return "the postings of hours " + ", ".join(str(h) for h in spec.kept_hours)
    if spec.daily_snapshot:
        return "one posting a day"
    return "every posting"


def archived(mis, spec) -> dict:
    """The archived documents of a product: their count, their size and the span of their posting times."""
    packages = mis.catalog.packages(spec.emil_id)
    sizes = [(mis.data_dir / p["path"]).stat().st_size for p in packages]
    posted = [p["posted_at"] for p in packages if p["posted_at"] is not None]
    return {"archived_docs": len(packages), "archived_mb": round(sum(sizes) / 1e6, 1),
            "mb_per_doc": round(sum(sizes) / len(sizes) / 1e6, 4) if sizes else None,
            "first_posted": min(posted).date() if posted else None, "last_posted": max(posted).date() if posted else None}


def listed(mis, spec) -> dict:
    """From the catalog's listings: the documents a day the fetch rule keeps, over the recent days, and the listing's own mean size.

    Postings with the same bytes count once, as the archive stores them once.
    """
    docs = mis.catalog.documents(spec.emil_id).filter(pl.col("posted_at").is_not_null())
    if docs.is_empty():
        return {"docs_per_day": None, "listed_mb_per_doc": None}
    now = datetime.now(timezone.utc)
    days = min(RECENT_DAYS, (now - docs["posted_at"].min()).total_seconds() / 86400)
    size = docs.filter(pl.col("size_bytes") > 0)["size_bytes"].mean()
    kept = wanted(spec, docs).filter(pl.col("posted_at") > now - timedelta(days=days))
    distinct = kept.filter(pl.col("is_archived"))["sha256"].n_unique() + kept.filter(~pl.col("is_archived")).height
    return {"docs_per_day": round(distinct / days, 3) if days >= 1 else None,
            "listed_mb_per_doc": round(size / 1e6, 4) if size is not None else None}


def sample(mis, spec) -> dict:
    """A public product's postings a day and the size of its newest document, from ERCOT now; nothing is kept."""
    for days in SAMPLE_DAYS:
        docs = mis.public_api.list_documents(spec, datetime.now(timezone.utc) - timedelta(days=days))
        if docs:
            size = sum(len(chunk) for chunk in mis.public_api.download(docs[-1].url))
            return {"docs_per_day": round(len(docs) / days, 3), "mb_per_doc": round(size / 1e6, 4), "size_from": "sample"}
    return {}


def inventory(mis, online: bool) -> pl.DataFrame:
    catalogue = {p["emilId"].upper(): p for p in mis.public_api.catalogue()} if online else {}
    rows = []
    for spec in em.PRODUCTS.values():
        ercot = catalogue.get(spec.emil_id, {})
        row = {"emil_id": spec.emil_id, "name": spec.name, "classification": spec.classification, "channel": spec.source,
               "keeps": keeps(spec), "parser": PARSERS[spec.emil_id].__name__.rsplit(".", 1)[-1] if spec.emil_id in PARSERS else None,
               "ercot_keeps_days": spec.display_days if spec.source == "ews" else ercot.get("archiveDuration"),
               "posted": ercot.get("generationFrequency"), "listed_docs": mis.catalog.documents(spec.emil_id).height,
               **archived(mis, spec), **listed(mis, spec)}
        row["size_from"] = "archive" if row["mb_per_doc"] is not None else None
        from_listing = row.pop("listed_mb_per_doc")
        if row["mb_per_doc"] is None and from_listing is not None:
            row.update(mb_per_doc=from_listing, size_from="listing")
        if online and spec.source == "public_api" and row["mb_per_doc"] is None:
            print(f"sampling {spec.emil_id} ...", flush=True)
            try:
                row.update(sample(mis, spec))
            except PublicApiError as error:
                print(f"  failed: {error}")
        known = row["docs_per_day"] is not None and row["mb_per_doc"] is not None
        month = round(row["docs_per_day"] * row["mb_per_doc"] * DAYS_PER_MONTH, 1) if known else None
        row["mb_per_month_as_kept"] = month if spec.is_fetched else None
        row["mb_per_month_if_every_posting"] = None if spec.is_fetched else month
        rows.append(row)
    return pl.DataFrame(rows, infer_schema_length=None)


if __name__ == "__main__":
    mis = em.open()
    table = inventory(mis, online="--offline" not in sys.argv)
    out = mis.data_dir / "reports" / "inventory"
    out.mkdir(parents=True, exist_ok=True)
    table.write_csv(out / "products.csv")
    shown = ["emil_id", "channel", "keeps", "parser", "ercot_keeps_days", "posted", "archived_docs", "archived_mb", "mb_per_doc", "docs_per_day",
             "mb_per_month_as_kept", "mb_per_month_if_every_posting"]
    with pl.Config(tbl_cols=-1, tbl_rows=-1, tbl_width_chars=260, fmt_str_lengths=30, tbl_hide_dataframe_shape=True, tbl_hide_column_data_types=True):
        print(table.select(shown).with_columns(pl.col("posted").cast(pl.String).str.replace("Chron - |Event - ", "")))
    print(f"wrote {out / 'products.csv'}")
