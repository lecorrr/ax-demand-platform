"""BigQuery as the warehouse uses it: files go in, queries are priced, rows come out.

The same promises are asked of the fake that other tests use, of the emulator with our own server in
front of it, and, where AXD_TEST_DATASET names a dataset, of BigQuery itself.
"""

import re
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from bigquery_stand_in import PROJECT, Answer, StandIn
from support import Chain, MemoryBigQuery, MemoryBucket, service

from axdemand.bigquery import KINDS, LEAST_PER_TABLE, BigQuery, GoogleBigQuery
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
# And what the models make of them.
MADE = KINDS | dict.fromkeys([pa.decimal128(18, 2), pa.decimal128(18, 4)], "NUMERIC")
MADE[pa.bool_()] = "BOOL"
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

    def quoted(self, name: str) -> str:
        return ".".join(f"`{part}`" for part in self.table(name).split("."))

    def file(self, *rows: tuple[object, ...], schema: pa.Schema = SCHEMA) -> dict[str, int]:
        """Put a file into the bucket as a night does, which writes no group of rows for none.

        Returns its address with the number of its rows, as a load wants to have them.
        """
        name = f"{uuid4().hex}.parquet"
        as_dicts = [dict(zip(schema.names, row, strict=True)) for row in rows]
        with parquet_writer(self.folder / name, schema) as writer:
            if rows:
                writer.write_table(pa.Table.from_pylist(as_dicts, schema=schema))
        self.bucket.create(name, self.folder / name)
        return {f"{self.bucket.address}/{name}": len(rows)}

    def rows(self, table: str, **how: Any) -> set[tuple[object, ...]]:
        found = self.bigquery.rows(self.table(table), **how).to_pylist()
        return {tuple(row.values()) for row in found}


REAL = pytest.param("real", marks=pytest.mark.cloud)
# What reads SQL as BigQuery does. The fake only looks for the names of tables.
READERS = [pytest.param("stand-in", marks=pytest.mark.bigquery), REAL]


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
        real = request.getfixturevalue("google_bigquery")
        tables = f"{service('AXD_TEST_DATASET', 'BigQuery')}.{own}_"
        yield Place(real, tables, request.getfixturevalue("google_bucket")(), tmp_path)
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
    assert not place.bigquery.has(place.table("T"))
    place.bigquery.load(place.table("T"), SCHEMA, place.file(OLD) | place.file(*NEW), "night")
    assert place.bigquery.has(place.table("T"))
    assert place.rows("T") == {OLD, *NEW}
    assert place.rows("T", only={"item": "a-2 "}) == {NEW[0]}
    assert place.rows("T", only={"place": "Kyiv", "item": "a-2 "}) == {NEW[0]}
    assert len(place.rows("T", limit=1)) == 1


def test_a_column_that_an_older_file_has_not_is_empty_there(place: Place) -> None:
    before = pa.schema([field for field in SCHEMA if field.name != "status"])
    files = place.file((OLD[0], *OLD[2:]), schema=before) | place.file(NEW[0])
    place.bigquery.load(place.table("T"), SCHEMA, files, "night")
    assert place.rows("T") == {(OLD[0], None, *OLD[2:]), NEW[0]}


def test_a_load_replaces_all_that_was_there(place: Place) -> None:
    for rows in ([OLD, *NEW], [NEW[0]], []):
        place.bigquery.load(place.table("T"), SCHEMA, place.file(*rows), "night")
        assert place.rows("T") == set(rows)


def test_a_load_that_fails_changes_nothing(place: Place) -> None:
    place.bigquery.load(place.table("T"), SCHEMA, place.file(OLD), "night")
    broken = place.folder / "broken.parquet"
    broken.write_text("PAR1, and then the power went")
    place.bucket.create(broken.name, broken)
    files = place.file(*NEW) | {f"{place.bucket.address}/{broken.name}": 1}
    with pytest.raises(BigQueryError, match=re.escape(place.table("T"))):
        place.bigquery.load(place.table("T"), SCHEMA, files, "night")
    assert place.rows("T") == {OLD}


def test_a_file_that_is_not_there_is_an_error(place: Place) -> None:
    """BigQuery has refused to load such a list, and it has also taken it and said nothing."""
    files = place.file(OLD) | {f"{place.bucket.address}/none.parquet": 1}
    with pytest.raises(BigQueryError, match=r"none\.parquet|rows instead of 2"):
        place.bigquery.load(place.table("T"), SCHEMA, files, "night")


@pytest.mark.parametrize("rows", [0, 2])
def test_a_table_with_other_rows_than_the_files_have_is_an_error(place: Place, rows: int) -> None:
    files = dict.fromkeys(place.file(OLD), rows)
    with pytest.raises(BigQueryError, match=f"took 1 rows instead of {rows}"):
        place.bigquery.load(place.table("T"), SCHEMA, files, "night")


@pytest.mark.parametrize("place", READERS[:1], indirect=True)
def test_rows_that_do_not_come_are_missed(place: Place, monkeypatch: pytest.MonkeyPatch) -> None:
    place.bigquery.load(place.table("T"), SCHEMA, place.file(OLD, *NEW), "night")
    whole = StandIn.answer

    def all_but_one_row(*asked: Any) -> Answer:
        answer = whole(*asked)
        answer.content.get("rows", [])[-1:] = []
        return answer

    monkeypatch.setattr(StandIn, "answer", all_but_one_row)
    with pytest.raises(BigQueryError, match="handed out 2 of 3 rows"):
        place.rows("T")
    with pytest.raises(BigQueryError, match="handed out 0 of 1 rows"):
        place.rows("T", only={"item": OLD[0]})


def test_a_query_has_a_price_once_its_tables_are_there(place: Place) -> None:
    query = f"select item, qty from {place.quoted('T')}"
    assert place.bigquery.price(query) is None
    place.bigquery.load(place.table("T"), SCHEMA, place.file(OLD, *NEW), "night")
    price = place.bigquery.price(query)
    assert price is not None
    assert LEAST_PER_TABLE < price < LEAST_PER_TABLE + 10_000


@pytest.mark.parametrize("place", READERS, indirect=True)
def test_a_query_has_no_price_before_its_columns_are_there(place: Place) -> None:
    """After an upgrade a model reads what the tables of last night do not have."""
    place.bigquery.load(place.table("T"), SCHEMA, place.file(OLD), "night")
    assert place.bigquery.price(f"select item from {place.quoted('T')}") is not None
    assert place.bigquery.price(f"select item, colour from {place.quoted('T')}") is None


@pytest.mark.parametrize("place", READERS, indirect=True)
def test_a_run_is_billed_for_all_its_queries_and_no_others(place: Place) -> None:
    from google.cloud import bigquery

    assert isinstance(place.bigquery, GoogleBigQuery)
    place.bigquery.load(place.table("T"), SCHEMA, place.file(OLD), "night")
    ours, of_others = str(uuid4()), str(uuid4())
    # What is not in the table yet makes a query a new one: a repeated one is answered for nothing.
    for run, item in ((ours, "1"), (ours, "2"), (of_others, "3")):
        config = bigquery.QueryJobConfig(labels={"dbt_invocation_id": run})
        sql = f"select * from {place.quoted('T')} where item = '{item}'"
        place.bigquery._client.query(sql, job_config=config).result()
    # What a reader asks for is no part of any run.
    place.bigquery.rows(place.table("T"), only={"item": "4"})
    an_hour_ago = datetime.now(tz=UTC) - timedelta(hours=1)
    assert place.bigquery.billed(ours, an_hour_ago) == 2 * LEAST_PER_TABLE
    assert place.bigquery.billed(of_others, an_hour_ago) == LEAST_PER_TABLE
    assert place.bigquery.billed(ours, datetime.now(tz=UTC) + timedelta(hours=1)) == 0


@pytest.mark.parametrize("place", READERS, indirect=True)
def test_a_cast_cannot_say_how_many_digits_there_are(place: Place) -> None:
    assert place.bigquery.price("select cast(1 as numeric) as amount") is not None
    assert place.bigquery.price("select cast(1 as numeric(18, 2)) as amount") is None


@pytest.mark.parametrize("place", [REAL], indirect=True)
def test_every_table_of_a_build_would_be_made(
    place: Place, built: Chain, described: dict[str, Any]
) -> None:
    """Asked on tables without rows, which is free. A night would name one mistake at a time.

    The stand-in is not asked: tests/test_cloud_warehouse.py does a whole night with it.
    """
    from google.api_core.exceptions import GoogleAPICallError
    from google.cloud import bigquery

    assert isinstance(place.bigquery, GoogleBigQuery)
    client, dry = place.bigquery._client, bigquery.QueryJobConfig(dry_run=True)

    def make(table: tuple[str, pa.Schema]) -> None:
        name, schema = table
        columns = [bigquery.SchemaField(field.name, MADE[field.type]) for field in schema]
        client.create_table(bigquery.Table(place.table(name), columns))

    def refusal(sql: str) -> str | None:
        try:
            client.query(re.sub(r"`[\w-]+`\.`\w+`\.`(\w+)`", place.quoted(r"\1"), sql), dry)
        except GoogleAPICallError as error:
            return str(error.message).partition("\n")[0]
        return None

    nodes = [n for n in described["nodes"].values() if n["resource_type"] in {"model", "test"}]
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(make, _tables_of(built, described)))
        said = list(pool.map(refusal, map(_statement, nodes)))
    refused = [f"{node['name']}: {why}" for node, why in zip(nodes, said, strict=True) if why]
    assert not refused, "\n".join(refused)
    assert len(said) > 100


def _statement(node: dict[str, Any]) -> str:
    """What makes a table of a query, as dbt writes it. It asks more of a query than to run."""
    config, columns, made = node["config"], node["columns"], node["compiled_code"]
    words = [f"create or replace table `a`.`b`.`{node['name']}_anew`"]
    if node["contract"]["enforced"]:
        types = [f"{name} {column['data_type']}" for name, column in columns.items()]
        words.append(f"({', '.join(types)})")
        made = f"select {', '.join(columns)} from ({made})"
    if days := config.get("partition_by"):
        words.append(f"partition by date_trunc({days['field']}, {days['granularity']})")
    if order := config.get("cluster_by"):
        words.append(f"cluster by {', '.join(order)}")
    return "\n".join([*words, f"as ({made})"])


def _tables_of(chain: Chain, described: dict[str, Any]) -> Iterator[tuple[str, pa.Schema]]:
    """What the queries of a build read, with the columns that it has in DuckDB."""
    lake = chain.platform.lake
    for table in described["sources"].values():
        source = table["source_name"]
        file = lake.folder(source, lake.nights(source)[0]) / f"{table['name']}.parquet"
        yield table["name"], pq.read_schema(file)
    with chain.platform.warehouse.read() as connection:
        for node in described["nodes"].values():
            if node["resource_type"] in {"model", "seed"}:
                yield node["name"], connection.table(node["name"]).limit(0).to_arrow_table().schema


def test_what_is_not_there_has_no_rows_to_give(place: Place) -> None:
    with pytest.raises(BigQueryError, match=r"[Nn]ot found"):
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
def test_bigquery_knows_kyiv_by_the_name_that_the_models_use(
    google_bigquery: GoogleBigQuery,
) -> None:
    """Zones have got new names, and this is the one thing the emulator may know and Google not."""
    sql = "select date(timestamp '2026-07-01 21:30:00', 'Europe/Kyiv') as day"
    assert [row.day for row in google_bigquery._client.query_and_wait(sql)] == [date(2026, 7, 2)]
