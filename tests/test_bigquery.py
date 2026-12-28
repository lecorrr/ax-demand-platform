"""BigQuery as the warehouse uses it: files go in, queries are priced, rows come out.

The same promises are asked of the fake that other tests use, of the emulator with our own server in
front of it, and, where AXD_TEST_DATASET names a dataset, of BigQuery itself.
"""

import os
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pyarrow as pa
import pytest
from bigquery_stand_in import PROJECT, StandIn
from support import MemoryBigQuery, MemoryBucket, service
from test_bucket import real_bucket

from axdemand.bigquery import LEAST_PER_TABLE, BigQuery, GoogleBigQuery
from axdemand.bucket import Bucket
from axdemand.errors import BigQueryError, WarehouseError
from axdemand.parquet import parquet_writer

# Every type that a source has.
SCHEMA = pa.schema(
    [
        ("item", pa.string()),
        ("status", pa.int32()),
        ("recid", pa.int64()),
        ("qty", pa.decimal128(32, 16)),
        ("changed_at", pa.timestamp("us")),
        ("night", pa.date32()),
    ]
)
FIRST, SECOND = date(2026, 3, 2), date(2026, 3, 3)
AT = datetime(2026, 3, 1, 22, 59, 59, 999999)  # noqa: DTZ001  # as the sources keep it
OLD = ("A-1", 1, 5_637_144_576, Decimal("-1.0000000000000001"), AT, FIRST)
NEW = [
    ("a-2 ", 0, -1, Decimal("9999999999999999.0000000000000000"), AT.replace(year=1900), SECOND),
    ("Ґ'`\\", None, None, None, None, SECOND),
]


@dataclass(frozen=True)
class Place:
    """A dataset, and a bucket that files are loaded from."""

    bigquery: BigQuery
    # What the name of every table begins with.
    tables: str
    bucket: Bucket
    folder: Path

    def table(self, name: str) -> str:
        return self.tables + name

    def file(self, *rows: tuple[object, ...], schema: pa.Schema = SCHEMA) -> str:
        """Put a file into the bucket as a night does, which writes no group of rows for none."""
        name = f"{uuid4().hex}.parquet"
        as_dicts = [dict(zip(schema.names, row, strict=True)) for row in rows]
        with parquet_writer(self.folder / name, schema) as writer:
            if rows:
                writer.write_table(pa.Table.from_pylist(as_dicts, schema=schema))
        self.bucket.create(name, self.folder / name)
        return f"{self.bucket.address}/{name}"

    def rows(self, table: str, **how: Any) -> set[tuple[object, ...]]:
        found = self.bigquery.rows(self.table(table), **how).to_pylist()
        return {tuple(row.values()) for row in found}


# What reads SQL as BigQuery does. The fake only looks for the names of tables.
READERS = [
    pytest.param("stand-in", marks=pytest.mark.bigquery),
    pytest.param("real", marks=pytest.mark.cloud),
]


@pytest.fixture(params=["fake", *READERS])
def place(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Place]:
    bucket = MemoryBucket()
    # The tables of a test have names of their own. BigQuery itself deletes them after a day.
    own = uuid4().hex[:8]
    if request.param == "fake":
        yield Place(MemoryBigQuery(bucket), f"{PROJECT}.promises.{own}_", bucket, tmp_path)
    elif request.param == "real":
        dataset = service("AXD_TEST_DATASET", "BigQuery")
        account = os.environ.get("AXD_TEST_DATASET_ACCOUNT", "")
        location = os.environ.get("AXD_BIGQUERY_LOCATION", "us-central1")
        real = GoogleBigQuery(dataset.partition(".")[0], location, 2**30, account)
        yield Place(real, f"{dataset}.{own}_", real_bucket(), tmp_path)
    else:
        emulator = service("AXD_TEST_BIGQUERY", "the BigQuery emulator")
        with StandIn(emulator, lambda uri: bucket.read(uri.partition("//lake/")[2])) as stand_in:
            for name, value in stand_in.sign_in(tmp_path).items():
                monkeypatch.setenv(name, value)
            # A dataset too, since other tests make theirs at the same time. The names of the tables
            # still have to differ: the emulator lists the rows of whichever has the name first.
            stand_in.make_dataset(f"promises_{own}")
            google = GoogleBigQuery(PROJECT, "us-central1", 2**30)
            yield Place(google, f"{PROJECT}.promises_{own}.{own}_", bucket, tmp_path)


def test_what_the_files_hold_comes_back(place: Place) -> None:
    files = [place.file(OLD), place.file(*NEW)]
    assert not place.bigquery.has(place.table("T"))
    assert place.bigquery.load(place.table("T"), SCHEMA, files, "night") == 3
    assert place.bigquery.has(place.table("T"))
    assert place.rows("T") == {OLD, *NEW}
    assert place.rows("T", only={"item": "a-2 "}) == {NEW[0]}
    assert place.rows("T", only={"place": "Kyiv", "item": "a-2 "}) == {NEW[0]}
    assert len(place.rows("T", limit=1)) == 1


def test_a_column_that_an_older_file_has_not_is_empty_there(place: Place) -> None:
    before = pa.schema([field for field in SCHEMA if field.name != "status"])
    files = [place.file((OLD[0], *OLD[2:]), schema=before), place.file(NEW[0])]
    assert place.bigquery.load(place.table("T"), SCHEMA, files, "night") == 2
    assert place.rows("T") == {(OLD[0], None, *OLD[2:]), NEW[0]}


def test_a_load_replaces_all_that_was_there(place: Place) -> None:
    for rows in ([OLD, *NEW], [NEW[0]], []):
        file = place.file(*rows)
        assert place.bigquery.load(place.table("T"), SCHEMA, [file], "night") == len(rows)
        assert place.rows("T") == set(rows)


def test_a_load_that_fails_changes_nothing(place: Place) -> None:
    file = place.file(OLD)
    place.bigquery.load(place.table("T"), SCHEMA, [file], "night")
    with pytest.raises(BigQueryError, match=r"none\.parquet"):
        place.bigquery.load(
            place.table("T"), SCHEMA, [file, f"{place.bucket.address}/none.parquet"], "night"
        )
    assert place.rows("T") == {OLD}


def test_a_query_has_a_price_once_its_tables_are_there(place: Place) -> None:
    quoted = ".".join(f"`{name}`" for name in place.table("T").split("."))
    query = f"select item, qty from {quoted}"
    assert place.bigquery.price(query) is None
    place.bigquery.load(place.table("T"), SCHEMA, [place.file(OLD, *NEW)], "night")
    price = place.bigquery.price(query)
    assert price is not None
    assert LEAST_PER_TABLE < price < LEAST_PER_TABLE + 10_000


@pytest.mark.parametrize("place", READERS, indirect=True)
def test_a_query_has_no_price_before_its_columns_are_there(place: Place) -> None:
    """After an upgrade a model reads what the tables of last night do not have."""
    place.bigquery.load(place.table("T"), SCHEMA, [place.file(OLD)], "night")
    quoted = ".".join(f"`{name}`" for name in place.table("T").split("."))
    assert place.bigquery.price(f"select item from {quoted}") is not None
    assert place.bigquery.price(f"select item, colour from {quoted}") is None


def test_what_is_not_there_has_no_rows_to_give(place: Place) -> None:
    with pytest.raises(BigQueryError, match="nowhere"):
        place.bigquery.rows(place.table("nowhere"))


def test_the_tables_belong_to_whoever_comes_first(place: Place) -> None:
    for _ in range(2):
        place.bigquery.claim(place.table("built_from"), "one")
        assert place.bigquery.has(place.table("built_from"))
    with pytest.raises(WarehouseError, match="built from another data folder") as refusal:
        place.bigquery.claim(place.table("built_from"), "two")
    assert not isinstance(refusal.value, BigQueryError), "asking again would not help"
    place.bigquery.claim(place.table("built_from"), "one")


def test_whoever_is_not_signed_in_is_told_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "/nowhere.json")
    with pytest.raises(BigQueryError, match=r"^BigQuery, signing in: .*nowhere\.json"):
        GoogleBigQuery("chain", "us-central1", 2**30).has("chain.axdemand.dim_item")


@pytest.mark.cloud
def test_bigquery_knows_kyiv_by_the_name_that_the_models_use() -> None:
    """Zones have got new names, and this is the one thing the emulator may know and Google not."""
    dataset = service("AXD_TEST_DATASET", "BigQuery")
    account = os.environ.get("AXD_TEST_DATASET_ACCOUNT", "")
    location = os.environ.get("AXD_BIGQUERY_LOCATION", "us-central1")
    google = GoogleBigQuery(dataset.partition(".")[0], location, 2**30, account)
    sql = "select date(timestamp '2026-07-01 21:30:00', 'Europe/Kyiv') as day"
    assert [row.day for row in google._client.query_and_wait(sql)] == [date(2026, 7, 2)]
