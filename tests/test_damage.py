"""Files that are not what was written: a disk that fails, a power cut, a helpful hand."""

import shutil
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
from support import LAST_NIGHT, Chain

from axdemand.errors import DatasetError, LandingError, RecordsError
from axdemand.orchestration import run_job
from axdemand.warehouse import Warehouse

A_NIGHT = date(2026, 3, 5)
GARBAGE = b"this was a database once" * 1000


@pytest.fixture
def copied(built: Chain, tmp_path: Path) -> Chain:
    return built.copy_to(tmp_path / "data")


# The lake --------------------------------------------------------------------------------------


def test_nothing_is_built_from_a_damaged_night_until_its_copy_is_back(
    built: Chain, copied: Chain
) -> None:
    """The file can still be read. It would only give other numbers."""
    platform = copied.platform
    folder = platform.lake.folder("ax", A_NIGHT)
    shutil.copyfile(folder / "INVENTTABLE.parquet", folder / "INVENTTRANS.parquet")
    with pytest.raises(LandingError, match=r"ax: missing or damaged: night=2026-03-05/INVENTTRANS"):
        copied.build()
    assert platform.incidents.built_on == LAST_NIGHT, "the tables are still those of the last build"
    assert copied.open_incidents()["the lake is as it was landed"].is_critical
    with pytest.raises(DatasetError, match=r"critical incidents are open: #.* the lake is as it"):
        platform.publish_dataset()

    shutil.copytree(built.platform.lake.folder("ax", A_NIGHT), folder, dirs_exist_ok=True)
    copied.build()
    platform.publish_dataset()
    assert set(copied.open_incidents()) == set(built.open_incidents())


def test_without_a_copy_everything_is_read_anew_and_no_number_of_today_is_lost(
    built: Chain, copied: Chain
) -> None:
    """What the runbook says: delete the night, and last night with it, and land again."""
    lake = copied.platform.lake
    for night in (A_NIGHT, LAST_NIGHT):
        shutil.rmtree(lake.folder("ax", night))
    copied.land()
    copied.build()
    assert set(copied.open_incidents()) == set(built.open_incidents())
    for table in ("fct_stock_daily", "fct_sales_daily"):
        rows = f"select * from {table} order by all"
        assert copied.rows(rows) == built.rows(rows), table


# What is made anew -----------------------------------------------------------------------------


@pytest.mark.parametrize("left", ["", '{"nodes": {'], ids=["empty", "half"])
def test_a_damaged_description_of_the_project_is_made_again(copied: Chain, left: str) -> None:
    warehouse = copied.platform.warehouse
    before = warehouse.manifest["nodes"].keys()
    (path,) = warehouse.target.glob("manifest*.json")
    path.write_text(left, encoding="utf-8")
    assert _again(warehouse).manifest["nodes"].keys() == before
    assert list(warehouse.target.glob("manifest*.json")) == [path]


def test_older_code_does_not_take_the_description_that_newer_code_left(
    copied: Chain, tmp_path: Path
) -> None:
    """Going back a version brings files that are older than the description."""
    project = tmp_path / "project"
    shutil.copytree(copied.platform.warehouse.dbt_dir, project)
    warehouse = Warehouse(project, copied.platform.settings.data_dir)
    check = project / "tests" / "only_in_newer_code.sql"
    check.write_text("select item_id from {{ ref('dim_item') }} where false", encoding="utf-8")
    newer = _again(warehouse).manifest["nodes"].keys()
    check.unlink()
    older = _again(warehouse).manifest["nodes"].keys()
    assert {name.split(".")[2] for name in newer - older} == {"only_in_newer_code"}


def _again(warehouse: Warehouse) -> Warehouse:
    """As the next process sees it, which has nothing in memory."""
    return replace(warehouse)


# What only a part of the platform needs ---------------------------------------------------------


def test_records_of_dagster_that_cannot_be_read_are_named(copied: Chain) -> None:
    """They hold the history of runs and nothing that a night needs."""
    platform = copied.platform
    assert run_job(platform, "landing").failures == ()
    home = platform.settings.data_dir / "dagster"
    files = list(home.rglob("*.db"))
    assert files
    for file in files:
        file.write_bytes(GARBAGE)
    with pytest.raises(RecordsError, match=r"data/dagster cannot be used: .* is not a database$"):
        run_job(platform, "landing")
    shutil.rmtree(home)
    assert run_job(platform, "landing").failures == ()
