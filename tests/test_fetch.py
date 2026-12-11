from datetime import date, datetime, timedelta, timezone

import polars as pl
import pytest

from conftest import zipped
from ercot_mis import BudgetError, Session
from ercot_mis.archive.documents import RemoteDoc
from ercot_mis.archive.ews import EwsError

NOW = datetime(2026, 9, 15, 12, tzinfo=timezone.utc)
KEPT_HOUR = 1 + 3 / 24  # days before NOW of 04:00 Central the day before, an hour the shift factor product keeps


def _doc(doc_id, payload, days_ago=1, size=None, operating_date=None, name=None):
    return RemoteDoc(
        report_type_id=11205,
        doc_id=doc_id,
        file_name=name or f"doc_{doc_id}.zip",
        report_group="CRR Network Model (Monthly)",
        operating_date=operating_date or (NOW - timedelta(days=days_ago)).date().isoformat(),
        posted_at=NOW - timedelta(days=days_ago),
        size_bytes=len(payload) if size is None else size,
        format="zip",
        url=f"https://example.invalid/?doclookupId={doc_id}",
    )


class FakeSource:
    def __init__(self, docs_and_payloads, fail=()):
        self.docs = [doc for doc, _ in docs_and_payloads]
        self.payloads = {doc.url: payload for doc, payload in docs_and_payloads}
        self.fail = set(fail)
        self.downloads = []

    def list_documents(self, product, start=None, end=None):
        return list(self.docs)

    def download(self, url):
        self.downloads.append(url)
        if url in self.fail:
            raise EwsError("HTTP 500 downloading a document")
        data = self.payloads[url]
        yield data[:4]
        yield data[4:]


@pytest.fixture
def payloads():
    return {"a": zipped({"JAN/model.csv": b"a"}), "b": zipped({"FEB/model.csv": b"bb"}), "c": zipped({"x": b"c"})}


def _mis(tmp_path, source):
    mis = Session(tmp_path)
    mis._ews = source
    return mis


def test_list_records_documents_and_refreshes_them(tmp_path, payloads):
    source = FakeSource([(_doc("a", payloads["a"]), payloads["a"])])
    with _mis(tmp_path, source) as mis:
        first = mis.list("NP7-800-M")
        second = mis.list("NP7-800-M")
    assert first.height == 1 and not first["is_archived"][0]
    assert second["first_listed_at"][0] == first["first_listed_at"][0]
    assert second["last_listed_at"][0] >= first["last_listed_at"][0]


def test_fetch_archives_indexes_and_resumes(tmp_path, payloads):
    docs = [(_doc(k, payloads[k], days_ago=i + 1), payloads[k]) for i, k in enumerate("abc")]
    source = FakeSource(docs, fail={docs[1][0].url})
    with _mis(tmp_path, source) as mis:
        result = mis.fetch("NP7-800-M")
        assert dict(zip(result["doc_id"], result["status"])) == {"a": "fetched", "b": "failed", "c": "fetched"}
        assert "file_name" not in result.columns
        assert mis.catalog.query("SELECT count(*) FROM archive_member")[0][0] == 2
        for sha in result.filter(pl.col("status") == "fetched")["sha256"]:
            assert (tmp_path / "archive" / "NP7-800-M" / f"{sha}.zip").is_file()

        source.fail.clear()
        source.downloads.clear()
        retry = mis.fetch("NP7-800-M")
        assert retry["doc_id"].to_list() == ["b"] and retry["status"].to_list() == ["fetched"]
        assert mis.fetch("NP7-800-M").height == 0
        assert mis.list("NP7-800-M")["is_archived"].all()


def test_size_mismatch_keeps_nothing(tmp_path, payloads):
    source = FakeSource([(_doc("a", payloads["a"], size=999), payloads["a"])])
    with _mis(tmp_path, source) as mis:
        result = mis.fetch("NP7-800-M")
        assert result["status"].to_list() == ["failed"]
        assert "listing says 999" in result["error"][0]
        assert not list((tmp_path / "archive" / "NP7-800-M").iterdir())
        assert mis.catalog.query("SELECT count(*) FROM archive_blob")[0][0] == 0


def test_budget_refuses_before_downloading(tmp_path, payloads):
    source = FakeSource([(_doc("a", payloads["a"], size=2_000_000_000), payloads["a"])])
    with _mis(tmp_path, source) as mis, pytest.raises(BudgetError, match="exceeds max_gb=1"):
        mis.fetch("NP7-800-M", max_gb=1)
    assert source.downloads == []


def test_operating_dates_select_days(tmp_path, payloads):
    docs = [(_doc(k, payloads[k], operating_date=f"2026-09-0{i + 1}"), payloads[k]) for i, k in enumerate("abc")]
    with _mis(tmp_path, FakeSource(docs)) as mis:
        result = mis.fetch("NP7-800-M", operating_dates=[date(2026, 9, 1), "2026-09-03"])
    assert sorted(result["doc_id"]) == ["a", "c"]


def test_xml_copies_are_left_where_a_listing_has_csv(tmp_path, payloads):
    docs = [(_doc("a", payloads["a"], days_ago=KEPT_HOUR, name="report_csv.zip"), payloads["a"]),
            (_doc("b", payloads["b"], days_ago=KEPT_HOUR, name="report_xml.zip"), payloads["b"])]
    with _mis(tmp_path, FakeSource(docs)) as mis:
        assert list(mis.fetch("NP6-607-CD")["doc_id"]) == ["a"]
    with _mis(tmp_path, FakeSource(docs[1:])) as mis:  # a listing with no CSV keeps its XML
        assert list(mis.fetch("NP6-607-CD")["doc_id"]) == ["b"]


def test_a_snapshot_with_kept_hours_keeps_those_hours_postings_and_is_not_a_windowed_product(tmp_path, payloads):
    from ercot_mis.daily import windowed_products

    docs = [(_doc("a", payloads["a"], days_ago=KEPT_HOUR, name="a_csv.zip"), payloads["a"]),  # 04:00 Central
            (_doc("b", payloads["b"], days_ago=KEPT_HOUR - 1 / 24, name="b_csv.zip"), payloads["b"]),  # 05:00 Central
            (_doc("c", payloads["c"], days_ago=KEPT_HOUR - 4 / 24, name="c_csv.zip"), payloads["c"])]  # 08:00 Central
    with _mis(tmp_path, FakeSource(docs)) as mis:
        assert sorted(mis.fetch("NP3-157-CD")["doc_id"]) == ["b", "c"]
        assert mis.fetch("NP3-157-CD").is_empty()
    assert "NP3-157-CD" not in {spec.emil_id for spec in windowed_products()}  # its window is days: a missed pull is not urgent


def test_a_daily_snapshot_without_operating_dates_goes_by_the_central_day_of_posting():
    from ercot_mis.archive.fetch import wanted
    from ercot_mis.archive.products import get_product

    posted = [datetime(2026, 9, 14, 9, tzinfo=timezone.utc), datetime(2026, 9, 14, 22, tzinfo=timezone.utc), datetime(2026, 9, 15, 6, tzinfo=timezone.utc)]
    listed = pl.DataFrame({"doc_id": ["a", "b", "c"], "file_name": ["a.zip", "b.zip", "c.zip"], "operating_date": [None, None, None], "posted_at": posted},
                          schema_overrides={"operating_date": pl.String})
    assert list(wanted(get_product("NP4-212-CD"), listed)["doc_id"]) == ["a", "c"]  # 06:00 UTC on the 15th is 01:00 Central on the 15th


def test_kept_hours_keep_only_the_postings_of_those_central_hours(tmp_path, payloads):
    docs = [(_doc("a", payloads["a"], days_ago=KEPT_HOUR, name="a_csv.zip"), payloads["a"]),  # 04:00 Central
            (_doc("b", payloads["b"], days_ago=KEPT_HOUR - 1 / 24, name="b_csv.zip"), payloads["b"]),  # 05:00 Central
            (_doc("c", payloads["c"], days_ago=KEPT_HOUR - 13 / 24, name="c_csv.zip"), payloads["c"])]  # 17:00 Central
    with _mis(tmp_path, FakeSource(docs)) as mis:
        assert sorted(mis.fetch("NP6-607-CD")["doc_id"]) == ["a", "c"]


def test_tracked_products_are_listed_not_fetched(tmp_path):
    with _mis(tmp_path, FakeSource([])) as mis, pytest.raises(ValueError, match="listed, not fetched"):
        mis.fetch("SYS-608-CD")


def test_ingest_links_local_files_to_listings_and_deduplicates(tmp_path, payloads):
    name = "man.00011205.example.20260817.doc_a.zip"
    source = FakeSource([(_doc("a", payloads["a"], name=name), payloads["a"])])
    local = tmp_path / "downloads"
    (local / "extracted").mkdir(parents=True)
    (local / name).write_bytes(payloads["a"])
    (local / "extracted" / "inner.zip").write_bytes(payloads["b"])  # inside an extracted copy: ignored
    (local / "readme.txt").write_text("not a document")

    with _mis(tmp_path / "data", source) as mis:
        mis.list("NP7-800-M")
        first = mis.ingest(local)
        again = mis.ingest(local)
        assert first.select("emil_id", "doc_id", "is_new_bytes").rows() == [("NP7-800-M", "a", True)]
        assert again["is_new_bytes"].to_list() == [False]
        assert mis.catalog.query("SELECT count(*) FROM archive_source")[0][0] == 1
        assert mis.fetch("NP7-800-M").height == 0
    assert source.downloads == []


def test_ingest_needs_a_product_for_unrecognized_names(tmp_path, payloads):
    path = tmp_path / "renamed.zip"
    path.write_bytes(payloads["a"])
    with _mis(tmp_path / "data", FakeSource([])) as mis:
        with pytest.raises(ValueError, match="pass product="):
            mis.ingest(path)
        assert mis.ingest(path, product="NP7-800-M")["doc_id"].to_list() == [None]


def test_listing_hides_file_names_and_urls(tmp_path, payloads):
    source = FakeSource([(_doc("a", payloads["a"]), payloads["a"])])
    with _mis(tmp_path, source) as mis:
        listed = mis.list("NP7-800-M")
        assert "file_name" not in listed.columns and "url" not in listed.columns
        # The catalog keeps them: fetch needs the URL and the suffix.
        assert mis.catalog.query("SELECT count(file_name) FROM remote_doc")[0][0] == 1


def test_transient_download_errors_are_retried_within_a_run(tmp_path, payloads):
    doc = _doc("a", payloads["a"])

    class Flaky(FakeSource):
        def download(self, url):
            self.downloads.append(url)
            if len(self.downloads) < 3:
                raise ConnectionError("read timed out")
            yield self.payloads[url]

    source = Flaky([(doc, payloads["a"])])
    with _mis(tmp_path, source) as mis:
        result = mis.fetch("NP7-800-M")
    assert result["status"].to_list() == ["fetched"] and len(source.downloads) == 3


def test_catalog_is_read_only_between_writes(tmp_path, payloads):
    import duckdb

    with _mis(tmp_path, FakeSource([(_doc("a", payloads["a"]), payloads["a"])])) as mis:
        mis.list("NP7-800-M")
        with pytest.raises(duckdb.Error):
            mis.catalog.query("DELETE FROM remote_doc")
        assert oct(mis.catalog.path.stat().st_mode & 0o777) == "0o600"


def test_reads_hold_no_catalog_connection(tmp_path, payloads):
    """A session that has read the catalog must not block a writer: each read opens and closes its own connection."""
    from ercot_mis.archive.catalog import Catalog

    with _mis(tmp_path, FakeSource([(_doc("a", payloads["a"]), payloads["a"])])) as mis:
        mis.list("NP7-800-M")
        mis.catalog.packages("NP7-800-M")
        mis.catalog.query("SELECT count(*) FROM remote_doc")
        writer = Catalog(mis.catalog.path)  # DuckDB refuses a second configuration on the same file while a read-only one is open
        writer.close()
