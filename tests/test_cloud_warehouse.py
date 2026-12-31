"""The warehouse in BigQuery: every landed night goes in, and what comes out is what DuckDB makes.

The fast tests have a fake in place of BigQuery and put into it what DuckDB has made. One test does
a whole night with the emulator, which reads SQL with Google's own parser. What that does and does
not show is in docs/bigquery.md.
"""

import re
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import date
from itertools import count
from pathlib import Path
from threading import Event
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
import pytest
from bigquery_stand_in import PROJECT, StandIn
from everyday import add_everyday_rows
from support import (
    EARLIER_NIGHT,
    SEED,
    Chain,
    Killed,
    KilledAfter,
    MemoryBigQuery,
    MemoryBucket,
    cloud_warehouse,
    service,
)

from axdemand.bigquery import BigQuery
from axdemand.bucket import GoogleBucket
from axdemand.cloud_lake import CloudLake
from axdemand.cloud_warehouse import GB, CloudWarehouse
from axdemand.compare import compare
from axdemand.contracts import ax_tables
from axdemand.datasets import Provenance, publish_forecast_dataset
from axdemand.errors import WarehouseError
from axdemand.explain import explain_day
from axdemand.landing import land_ax, land_carrier
from axdemand.orchestration import run_job
from axdemand.simulator import world
from axdemand.simulator.chain import Size
from axdemand.simulator.judge import judge

DATASET = f"{PROJECT}.axdemand"
MARK = f"{DATASET}.built_from"
# The emulator joins row by row, so the chain is as small as one can be.
SMALLEST = Size(3, 9, date(2026, 1, 5), date(2026, 3, 2), date(2026, 3, 9))
WEEK = (
    "late-correction", "unknown-code", "lost-changes", "inventory-close", "balance-drift",
    "double-posting", "archived-papers",
)  # fmt: skip

InBigQuery = Callable[[Chain, BigQuery], CloudWarehouse]


@pytest.fixture
def in_bigquery(described: dict[str, Any]) -> InBigQuery:
    """The warehouse of a chain with its tables in this BigQuery."""

    def make(chain: Chain, bigquery: BigQuery) -> CloudWarehouse:
        warehouse = cloud_warehouse(chain, bigquery, MemoryBucket())
        vars(warehouse)["manifest"] = described  # it takes seconds to make
        return warehouse

    return make


class Landed(MemoryBigQuery):
    """BigQuery that finds the files of a chain where they were landed."""

    def __init__(self, chain: Chain) -> None:
        super().__init__(MemoryBucket())
        self.find(chain)

    def find(self, chain: Chain) -> None:
        """Have what is in the lake of this chain now, and nothing else."""
        self.bucket = MemoryBucket()
        lake = CloudLake(chain.platform.lake.root, self.bucket)
        for source in ("ax", "carrier"):
            for night in lake.nights(source):
                manifest = lake.manifest(source, night)
                for name in manifest.tables:
                    address = lake.address_of(manifest, name)
                    self.bucket.create(address.partition("//lake/")[2], lake.file(manifest, name))


@pytest.fixture
def made(built: Chain, tmp_path: Path) -> tuple[Chain, MemoryBigQuery]:
    """A chain after its last night, and BigQuery with the tables that DuckDB has made of it."""
    chain = built.copy_to(tmp_path / "data")
    bigquery = Landed(chain)
    for node in chain.platform.warehouse.manifest["nodes"].values():
        if node["resource_type"] in {"model", "seed"}:
            with chain.platform.warehouse.read() as connection:
                rows = connection.table(node["name"]).to_arrow_table()
            bigquery.tables[f"{DATASET}.{node['name']}"] = _as_bigquery_has_it(rows)
    return chain, bigquery


def _as_bigquery_has_it(rows: pa.Table) -> pa.Table:
    """It has one type for whole numbers, and two for decimals."""

    def kind(found: pa.DataType) -> pa.DataType:
        if pa.types.is_integer(found):
            return pa.int64()
        return pa.decimal128(38, 9) if pa.types.is_decimal(found) and found.scale <= 9 else found

    return rows.cast(pa.schema([(field.name, kind(field.type)) for field in rows.schema]))


# What dbt will ask -----------------------------------------------------------------------------


def test_the_sql_of_every_query_is_known_before_it_runs(
    described: dict[str, Any], built: Chain
) -> None:
    assert described["nodes"].keys() == built.platform.warehouse.manifest["nodes"].keys()
    for node in described["nodes"].values():
        if node["resource_type"] != "seed":
            sql = node["compiled_code"]
            assert "select" in sql, node["name"]
            assert "read_parquet" not in sql, node["name"]
            assert "timezone(" not in sql, node["name"]


# The landed nights -----------------------------------------------------------------------------


def test_every_landed_row_goes_in_and_a_night_later_too(
    chain: Chain, in_bigquery: InBigQuery
) -> None:
    for _ in range(2):
        chain.next_night()
        bigquery = Landed(chain)
        in_bigquery(chain, bigquery).prepare()
        lake = chain.platform.lake
        for table in [*ax_tables(), "landed_tables"]:
            nights = [lake.manifest("ax", night) for night in lake.nights("ax")]
            found = bigquery.tables[f"{PROJECT}.axdemand_ax.{table}"]
            assert found.num_rows == sum(night.tables[table].rows for night in nights), table
            assert set(found["_night"].to_pylist()) <= set(lake.nights("ax")), table
        shipments = bigquery.tables[f"{PROJECT}.axdemand_carrier.shipments"]
        assert set(shipments["_night"].to_pylist()) == set(lake.nights("carrier"))


def test_a_column_that_came_later_is_empty_before(chain: Chain, in_bigquery: InBigQuery) -> None:
    platform = chain.platform
    tables = ax_tables()
    items = tables["INVENTTABLE"]
    fewer = tuple(column for column in items.columns if column.name != "NAMEALIAS")
    assert len(fewer) == len(items.columns) - 1
    before = [*(tables | {"INVENTTABLE": replace(items, columns=fewer)}).values()]
    land_ax(platform.ax, before, platform.lake, platform.night, platform.clock)
    land_carrier(platform.carrier, platform.lake, platform.night, platform.clock)
    first = platform.night
    chain.next_night()
    bigquery = Landed(chain)
    in_bigquery(chain, bigquery).prepare()
    found = bigquery.tables[f"{PROJECT}.axdemand_ax.INVENTTABLE"].to_pylist()
    assert {row["NAMEALIAS"] is None for row in found if row["_night"] == first} == {True}


def test_a_table_that_was_never_landed_is_named(chain: Chain, in_bigquery: InBigQuery) -> None:
    platform = chain.platform
    some = [table for name, table in ax_tables().items() if name != "INVENTDIM"]
    land_ax(platform.ax, some, platform.lake, platform.night, platform.clock)
    land_carrier(platform.carrier, platform.lake, platform.night, platform.clock)
    with pytest.raises(WarehouseError, match="INVENTDIM has not been landed yet"):
        in_bigquery(chain, Landed(chain)).prepare()


def test_a_row_that_is_lost_on_the_way_stops_the_build(
    chain: Chain, in_bigquery: InBigQuery
) -> None:
    chain.land()
    bigquery = Landed(chain)
    files = bigquery.bucket.objects
    (name,) = (name for name in files if "/INVENTTRANS-" in name)
    rows = pq.read_table(pa.BufferReader(files[name]))
    shorter = pa.BufferOutputStream()
    pq.write_table(rows.slice(1), shorter)
    files[name] = shorter.getvalue().to_pybytes()
    missing_one = f"INVENTTRANS: took {rows.num_rows - 1} rows instead of {rows.num_rows}$"
    with pytest.raises(WarehouseError, match=missing_one):
        in_bigquery(chain, bigquery).prepare()


@pytest.mark.parametrize("calls", [1, 2, 12, 21])
def test_a_load_that_was_cut_off_is_made_good_by_the_next(
    chain: Chain, in_bigquery: InBigQuery, calls: int
) -> None:
    chain.land()
    whole = Landed(chain)
    in_bigquery(chain, whole).prepare()
    chain.platform.settings.data_dir.joinpath("name-in-bigquery").unlink()
    bigquery = Landed(chain)
    with pytest.raises(Killed):
        in_bigquery(chain, KilledAfter(bigquery, calls)).prepare()
    in_bigquery(chain, bigquery).prepare()
    assert bigquery.tables.keys() == whole.tables.keys()
    assert all(bigquery.tables[name].equals(rows) for name, rows in whole.tables.items())


def test_the_tables_belong_to_one_data_folder(
    chain: Chain, in_bigquery: InBigQuery, tmp_path: Path
) -> None:
    chain.land()
    bigquery = Landed(chain)
    here = in_bigquery(chain, bigquery)
    assert not here.is_there()
    here.prepare()
    assert here.is_there()
    there = chain.copy_to(tmp_path / "other")
    (there.platform.settings.data_dir / "name-in-bigquery").unlink()
    loaded = dict(bigquery.tables)
    with pytest.raises(WarehouseError, match=f"beside {MARK} are built from another data folder"):
        in_bigquery(there, bigquery).prepare()
    assert all(rows is loaded[name] for name, rows in bigquery.tables.items()), "nothing was loaded"
    # A new chain in the same folder takes the place of the old one there too.
    chain.platform.reset()
    chain.land()
    bigquery.find(chain)
    in_bigquery(chain, bigquery).prepare()


# What it costs ---------------------------------------------------------------------------------


def test_a_build_that_would_read_too_much_is_refused_before_it_runs(
    made: tuple[Chain, MemoryBigQuery], in_bigquery: InBigQuery
) -> None:
    chain, bigquery = made
    warehouse = in_bigquery(chain, bigquery)
    warehouse.prepare()
    said = warehouse.cost()
    assert said.startswith("0.0 GB billed, after dry runs said ")
    assert said.endswith(" at most; 10 are allowed")
    with pytest.raises(WarehouseError, match=r"up to \d\.\d GB .* allows 1: no query was run"):
        replace(warehouse, max_gb=1).prepare()


def test_a_check_has_a_price_like_a_model(
    made: tuple[Chain, MemoryBigQuery], in_bigquery: InBigQuery
) -> None:
    chain, bigquery = made
    # No model reads this table, and one check does.
    del bigquery.tables[f"{DATASET}.int_stock_against_ax"]
    warehouse = in_bigquery(chain, bigquery)
    warehouse.prepare()
    assert warehouse.cost().endswith(" at most (queries without a price: 1); 10 are allowed")


def test_what_google_billed_for_both_runs_of_a_build_is_added_up(
    chain: Chain, in_bigquery: InBigQuery
) -> None:
    chain.land()
    bigquery = Landed(chain)
    warehouse = in_bigquery(chain, bigquery)
    bigquery.bills = {"the tables": GB, "the checks": 2 * GB}
    # Of a check dbt knows its last query, and that one counts what the check has found.
    counted = [{"adapter_response": {"bytes_billed": 0}}]
    runs = [{"metadata": _run(name), "results": counted} for name in bigquery.bills]
    warehouse.note(runs[0])
    assert warehouse.cost() == "", "nobody knows what the build was allowed"
    for _ in range(2):
        warehouse.prepare()
        for run in runs:
            warehouse.note(run)
        assert warehouse.cost().startswith("3.0 GB billed, after dry runs said ")
        assert "queries without a price" in warehouse.cost(), "no model has a table yet"
    (warehouse.target / "cost.json").write_text("{")
    assert warehouse.cost() == ""


def test_a_build_is_good_though_google_does_not_say_what_it_billed(
    chain: Chain, in_bigquery: InBigQuery
) -> None:
    chain.land()
    bigquery = Landed(chain)
    warehouse = in_bigquery(chain, bigquery)
    warehouse.prepare()
    bigquery.bills = {"the checks": GB}
    for name in ("the tables", "the checks"):
        warehouse.note({"metadata": _run(name), "results": []})
    assert warehouse.cost().startswith("? GB billed (nothing is known of the tables), after dry ")


def _run(name: str) -> dict[str, str]:
    return {"invocation_id": name, "invocation_started_at": "2026-12-31T09:00:00.000001Z"}


# What is read of it ----------------------------------------------------------------------------


def test_what_is_published_and_said_is_the_same_from_both(
    made: tuple[Chain, MemoryBigQuery], in_bigquery: InBigQuery, tmp_path: Path
) -> None:
    chain, bigquery = made
    platform = chain.platform
    here, there = platform.warehouse, in_bigquery(chain, bigquery)
    provenance = Provenance(platform.clock.now(), {})
    published = [
        publish_forecast_dataset(warehouse, platform.contract, tmp_path / name, provenance)
        for name, warehouse in (("here", here), ("there", there))
    ]
    assert published[0] == published[1]
    dataset = platform.dataset
    assert list(judge(there, platform.world, dataset)) == list(judge(here, platform.world, dataset))
    days = chain.rows(
        f"""
        select location_id, item_id, business_day
        from fct_stock_daily
        where business_day = date '{EARLIER_NIGHT}'
        order by all
        """
    )
    assert len(days) > 20
    for location, item, day in days[::3]:
        assert list(explain_day(there, location, item, day)) == list(
            explain_day(here, location, item, day)
        )


def test_no_more_is_fetched_than_was_asked_for(
    made: tuple[Chain, MemoryBigQuery], in_bigquery: InBigQuery
) -> None:
    chain, bigquery = made
    there = in_bigquery(chain, bigquery)
    (item,) = chain.rows("select min(item_id) from dim_item")
    with there.read("fct_stock_daily", "dim_location", only={"item_id": item[0]}) as connection:
        assert connection.sql("select distinct item_id from fct_stock_daily").fetchall() == [item]
        assert len(connection.table("dim_location")) == len(chain.rows("from dim_location"))
    quoted = there.manifest["nodes"]["model.axdemand.fct_stock_daily"]["relation_name"]
    assert len(there.first_rows(quoted, 2)) == 2


def test_a_row_that_only_one_of_them_has_is_found(
    made: tuple[Chain, MemoryBigQuery], in_bigquery: InBigQuery
) -> None:
    chain, bigquery = made
    here, there = chain.platform.warehouse, in_bigquery(chain, bigquery)
    models = [n for n in here.manifest["nodes"].values() if n["resource_type"] == "model"]
    (view,) = [n["name"] for n in models if n["config"]["materialized"] == "view"]
    # Its rows are millions, and they are in the tables that are made of it.
    del bigquery.tables[f"{DATASET}.{view}"]
    found = list(compare(here, there))
    assert all(table.is_same for table in found)
    assert {table.table for table in found} == {n["name"] for n in models} - {view}
    name = f"{DATASET}.fct_stock_daily"
    days = bigquery.tables[name]
    changed = pc.add(days["closing_units"], pa.array([1] + [0] * (len(days) - 1)))
    where = days.schema.get_field_index("closing_units")
    bigquery.tables[name] = days.set_column(where, "closing_units", changed)
    weeks = bigquery.tables[f"{DATASET}.calendar_weeks"]
    bigquery.tables[f"{DATASET}.calendar_weeks"] = pa.concat_tables([weeks, weeks])
    different = {table.table: table for table in compare(here, there) if not table.is_same}
    assert different.keys() == {"calendar_weeks", "fct_stock_daily"}
    assert len(different["fct_stock_daily"].only_here) == 1
    assert len(different["fct_stock_daily"].only_there) == 1
    assert len(different["calendar_weeks"].only_there) == len(weeks)
    bigquery.tables[f"{DATASET}.calendar_weeks"] = weeks.drop_columns(["week_start"])
    with pytest.raises(WarehouseError, match=r"^calendar_weeks has the columns "):
        list(compare(here, there))


def test_a_slow_table_holds_up_no_other(
    made: tuple[Chain, MemoryBigQuery], in_bigquery: InBigQuery, monkeypatch: pytest.MonkeyPatch
) -> None:
    chain, bigquery = made
    fetch, asked, one_is_known = bigquery.rows, count(1), Event()

    def slowly(table: str) -> pa.Table:
        if next(asked) == 1:
            assert one_is_known.wait(timeout=20)
        return fetch(table)

    monkeypatch.setattr(bigquery, "rows", lambda table, **_: slowly(table))
    tables = compare(chain.platform.warehouse, in_bigquery(chain, bigquery))
    assert next(tables).is_same
    one_is_known.set()
    assert all(table.is_same for table in tables)


# A whole night ---------------------------------------------------------------------------------


@pytest.fixture
def stand_in(
    storage_stand_in: GoogleBucket, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[StandIn]:
    """BigQuery as `axd` and dbt reach it, with the bucket that it loads from."""
    emulator = service("AXD_TEST_BIGQUERY", "the BigQuery emulator")
    path = f"{storage_stand_in.address}/"
    with StandIn(emulator, lambda uri: storage_stand_in.read(uri.removeprefix(path))) as google:
        for name, value in google.sign_in(tmp_path).items():
            monkeypatch.setenv(name, value)
        for dataset in ("", "_ax", "_carrier", "_checks"):
            google.make_dataset(f"axdemand{dataset}")
        yield google


@pytest.mark.bigquery
def test_a_night_in_bigquery_makes_the_same_rows_and_finds_the_same_trouble(
    stand_in: StandIn,
    storage_stand_in: GoogleBucket,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(world.SIZES, "smallest", SMALLEST)
    here = Chain.at(tmp_path / "data")
    world.build_world(here.platform.world.folder, "smallest", SEED)
    add_everyday_rows(here.platform.world)
    here.land()
    for fault in WEEK:
        here.next_night(fault)
    there = here.copy_to(tmp_path / "with-bigquery", warehouse="bigquery", bigquery_project=PROJECT,
                         lake=storage_stand_in.address)  # fmt: skip
    failures = [run_job(chain.platform, "nightly").failures for chain in (here, there)]
    assert failures[0] == failures[1]
    found = {
        name: (trouble.message, trouble.is_critical, trouble.failures)
        for name, trouble in there.open_incidents().items()
    }
    assert found.keys() == {
        "ledger_codes_are_known", "posted_rows_are_still_in_ax", "restored_stock_matches_ax",
        "till_sales_match_the_ledger",
    }  # fmt: skip
    assert found == {
        name: (trouble.message, trouble.is_critical, trouble.failures)
        for name, trouble in here.open_incidents().items()
    }
    billed = there.platform.warehouse.cost()
    assert re.match(r"[1-9]\.\d GB billed, ", billed), f"dbt's queries carry its run: {billed}"
    with there.platform.compare() as tables:
        compared = list(tables)
    assert [table.table for table in compared if not table.is_same] == []
    assert all(table.rows for table in compared), "a table without rows would show nothing"
