"""Published files: complete, never changed, and refused when they would tell another story."""

import shutil
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import duckdb
import pyarrow as pa
import pytest
from support import Chain, page_version

from axdemand.catalogue import DatasetContract
from axdemand.datasets import (
    Provenance,
    PublishedDataset,
    PublishedManifest,
    check_published,
    publish_forecast_dataset,
)
from axdemand.errors import DatasetError, WarehouseError
from axdemand.nights import landing_moment
from axdemand.warehouse import Finding, Warehouse

MONDAY = date(2026, 3, 2)
CONTRACT = DatasetContract(
    1,
    {
        "demand_features": {"as_of": "date", "item_id": "string", "units_4w": "bigint"},
        "demand_targets": {"item_id": "string", "weekly_units_sold": "bigint"},
    },
)


def provenance(by: str) -> Provenance:
    return Provenance(landing_moment(MONDAY), {"by": by})


class Small:
    """A warehouse of a few rows, and a dataset to publish them as."""

    def __init__(self, folder: Path) -> None:
        self.warehouse = Warehouse(folder / "dbt", folder)
        self.root = folder / "published"
        self.published = PublishedDataset(self.root, "forecast_dataset", 1)
        self.change(
            "create table demand_features (as_of date, item_id text, units_4w bigint)",
            "create table demand_targets (item_id text, weekly_units_sold bigint)",
            "insert into demand_targets values ('A', 3), ('B', 0)",
            "insert into demand_features values ('2026-03-02', 'A', 10), ('2026-03-02', 'B', 5)",
        )

    def change(self, *statements: str) -> None:
        with duckdb.connect(str(self.warehouse.database)) as connection:
            for statement in statements:
                connection.execute(statement)

    def next_monday(self) -> None:
        self.change(
            "insert into demand_features select max(as_of) + 7, 'A', 11 from demand_features"
        )

    def publish(self, contract: DatasetContract = CONTRACT) -> PublishedManifest:
        return publish_forecast_dataset(self.warehouse, contract, self.root, provenance("test"))


@pytest.fixture
def small(tmp_path: Path) -> Small:
    return Small(tmp_path)


def test_a_dataset_is_the_tables_of_the_contract_in_its_columns(small: Small) -> None:
    small.change("alter table demand_features add column not_agreed int")
    manifest = small.publish()
    assert manifest.as_of == MONDAY
    features = small.published.read(MONDAY, "demand_features")
    assert features.column_names == ["as_of", "item_id", "units_4w"]
    assert features.to_pylist() == [
        {"as_of": MONDAY, "item_id": "A", "units_4w": 10},
        {"as_of": MONDAY, "item_id": "B", "units_4w": 5},
    ]


def test_a_reader_who_knows_nothing_of_folders_sees_every_snapshot(small: Small) -> None:
    """DuckDB takes a folder named as_of=... for a column, and lets it win over the one inside."""
    small.next_monday()
    small.publish()
    (path,) = small.root.rglob("demand_features.parquet")
    query = f"select as_of, count(*) from '{path}' group by all order by all"
    found = duckdb.execute(query).fetchall()
    assert found == [(MONDAY, 2), (MONDAY + timedelta(days=7), 1)]
    assert page_version(path) == 1


def test_a_date_that_is_published_stays_as_it_is(small: Small) -> None:
    first = small.publish()
    small.change("update demand_targets set weekly_units_sold = 99")
    assert small.publish() == first
    assert small.published.read(MONDAY, "demand_targets")["weekly_units_sold"].to_pylist() == [3, 0]


def test_outcomes_may_be_corrected_and_features_may_not(small: Small) -> None:
    """What was sold is known better every week. What was known on a morning is history."""
    small.publish()
    small.next_monday()
    small.change("update demand_targets set weekly_units_sold = 4 where item_id = 'A'")
    assert small.publish().as_of == MONDAY + timedelta(days=7)
    small.next_monday()
    small.change("update demand_features set units_4w = 6 where as_of = '2026-03-02'")
    with pytest.raises(
        DatasetError, match="1 published snapshots would change: demand_features of 2026-03-02"
    ):
        small.publish()
    assert small.published.dates() == [MONDAY, MONDAY + timedelta(days=7)]


@pytest.mark.parametrize(
    "change",
    [
        "delete from demand_features where as_of = '2026-03-02'",
        "insert into demand_features values ('2026-03-02', 'C', 0)",
        "update demand_features set units_4w = null where as_of = '2026-03-02' and item_id = 'B'",
    ],
)
def test_every_way_a_snapshot_can_change_is_noticed(small: Small, change: str) -> None:
    small.publish()
    small.next_monday()
    small.change(change)
    with pytest.raises(DatasetError, match="published snapshots would change"):
        small.publish()


def test_a_new_column_does_not_change_what_was_published(small: Small) -> None:
    small.publish()
    small.next_monday()
    small.change("alter table demand_features add column price bigint default 7")
    wider = {**CONTRACT.tables["demand_features"], "price": "bigint"}
    manifest = small.publish(DatasetContract(1, {**CONTRACT.tables, "demand_features": wider}))
    assert "price" in manifest.tables["demand_features"].columns


def test_an_empty_table_is_not_published(small: Small) -> None:
    small.change("delete from demand_targets")
    with pytest.raises(DatasetError, match="nothing to publish in demand_targets"):
        small.publish()


def test_a_warehouse_without_a_snapshot_says_what_is_missing(small: Small) -> None:
    small.change("delete from demand_features")
    with pytest.raises(DatasetError, match="there is no snapshot yet"):
        small.publish()


def test_a_file_that_was_changed_is_not_read(small: Small) -> None:
    small.publish()
    assert check_published(small.published) == 2
    path = small.published.folder_of(MONDAY) / "demand_targets.parquet"
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(DatasetError, match=r"demand_targets\.parquet is not the file that was"):
        small.published.read(MONDAY, "demand_targets")
    with pytest.raises(DatasetError, match=r"demand_targets\.parquet is not the file that was"):
        check_published(small.published)


def test_an_earlier_version_is_checked_as_long_as_it_is_there(small: Small) -> None:
    """Somebody may still read it. That is why it stays when a new version begins."""
    small.publish()
    file = small.published.folder_of(MONDAY) / "demand_features.parquet"
    second = replace(small.published, version=2)
    assert check_published(second) == 2
    file.write_bytes(file.read_bytes() + b" ")
    with pytest.raises(DatasetError, match=r"v1/.* is not the file that was published"):
        check_published(second)


def test_what_was_never_published_is_named(small: Small) -> None:
    with pytest.raises(DatasetError, match="no forecast_dataset has been published yet"):
        small.published.newest()
    with pytest.raises(DatasetError, match="forecast_dataset as of 2026-03-02 has not been"):
        small.published.read(MONDAY, "demand_features")
    small.publish()
    with pytest.raises(DatasetError, match="has no table demand_wishes"):
        small.published.read(MONDAY, "demand_wishes")


def test_the_same_rows_have_the_same_digest_wherever_they_are_published(tmp_path: Path) -> None:
    rows = {"t": pa.table({"a": [1, 2]})}
    digests = {
        PublishedDataset(tmp_path / name, "x", 1).publish(MONDAY, rows, provenance(name)).digest
        for name in ("one", "two")
    }
    assert len(digests) == 1


def test_nothing_is_published_from_a_build_that_did_not_come_to_its_end(chain: Chain) -> None:
    """Some of its tables may be of tonight, and others of the night before."""
    platform = chain.platform
    platform.incidents.begin_build()
    platform.incidents.end_build(platform.night)
    assert platform.incidents.built_on == platform.night
    platform.require_sound_data()
    platform.incidents.begin_build()
    assert platform.incidents.built_on is None
    with pytest.raises(DatasetError, match="was not built to its end: run `axd night` again"):
        platform.publish_dataset()
    assert "the dataset is published" in chain.open_incidents()


def test_a_dataset_names_the_night_it_was_built_on_and_no_later_one(
    built_earlier: Chain, tmp_path: Path
) -> None:
    chain = built_earlier.copy_to(tmp_path / "data")
    platform = chain.platform
    built_on = platform.lake.manifest("ax", platform.night)
    chain.next_night()  # which is landed, and not built
    manifest = platform.publish_dataset()
    assert built_on.position is not None
    assert manifest.as_of == built_on.night < platform.night
    assert manifest.made_from == {
        "code": platform.code,
        "ax": f"night {built_on.night}, version {built_on.position.version}",
    }


def test_a_build_without_room_for_its_tables_does_not_begin(
    chain: Chain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It would take the last of the disk, and nothing could be written down about it."""
    warehouse = chain.platform.warehouse
    warehouse.data_dir.mkdir(exist_ok=True)
    with warehouse.database.open("wb") as file:
        file.truncate(300 * 2**20)
    usage = shutil.disk_usage(warehouse.data_dir)

    def leave(megabytes: int) -> None:
        free = usage._replace(free=megabytes * 2**20)
        monkeypatch.setattr(shutil, "disk_usage", lambda _: free)

    leave(399)
    with pytest.raises(WarehouseError, match=r"399 MB are free in .*, and a build takes 400"):
        warehouse.require_room()
    leave(400)
    warehouse.require_room()


def test_nothing_is_published_while_the_data_is_known_to_be_wrong(chain: Chain) -> None:
    chain.platform.incidents.begin_build()
    chain.platform.incidents.end_build(chain.platform.night)
    finding = Finding(
        "restored_stock_matches_ax", True, False, "demand_data", "stock-differs-from-ax", 3, "", []
    )
    chain.platform.incidents.record(chain.platform.night, [finding])
    with pytest.raises(DatasetError, match="while critical incidents are open: #1 restored_stock"):
        chain.platform.publish_dataset()
    assert "the dataset is published" in chain.open_incidents()
