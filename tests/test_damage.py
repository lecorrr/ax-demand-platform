"""Files that are not what was written: a disk that fails, a power cut, a helpful hand."""

import shutil
from datetime import date
from pathlib import Path

import pytest
from support import LAST_NIGHT, Chain

from axdemand.errors import DatasetError, LandingError

A_NIGHT = date(2026, 3, 5)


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
