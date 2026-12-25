"""The catalogue's rules: each is broken once here, and the project itself keeps them all."""

import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from support import Chain

from axdemand.catalogue import (
    CatalogueColumn,
    CatalogueFiles,
    DatasetContract,
    Model,
    breaking_changes,
    broken_rules,
    check_catalogue,
    shared_models,
    write_catalogue,
)
from axdemand.errors import CatalogueError

OWNERS = ["demand_data", "supply_chain"]
SALES = Model(
    name="fct_sales_daily",
    description="Units sold of an item in a store on a day.",
    owner="demand_data",
    access="protected",
    has_contract=True,
    fact="sale",
    grain=("location_id", "business_day"),
    measures=("units_sold",),
    columns=(
        CatalogueColumn("location_id", "string", "The store."),
        CatalogueColumn("business_day", "date", "The day."),
        CatalogueColumn("units_sold", "bigint", "Units sold."),
    ),
    tested_grains=(("business_day", "location_id"),),
    never_null=frozenset({"location_id", "business_day"}),
    checks=(),
    read_by=(),
)


def test_a_model_that_keeps_the_rules_has_no_problems() -> None:
    assert broken_rules([SALES], OWNERS) == []


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"owner": ""}, "fct_sales_daily has no owner"),
        ({"owner": "nobody"}, "fct_sales_daily has no owner"),
        ({"has_contract": False}, "fct_sales_daily has no enforced contract"),
        ({"description": ""}, "fct_sales_daily has no description"),
        ({"fact": ""}, "fct_sales_daily does not name its fact"),
        ({"grain": ()}, "fct_sales_daily does not say what one row is"),
        ({"tested_grains": ()}, "no `one_row_per` test on its grain (location_id, business_day)"),
        ({"tested_grains": (("location_id",),)}, "no `one_row_per` test on its grain"),
        (
            {"never_null": frozenset({"location_id"})},
            "fct_sales_daily.business_day is part of the grain and has no not_null test",
        ),
        ({"measures": ("units",)}, "`units` is in its grain or measures and is not a column"),
        (
            {"columns": (*SALES.columns[:2], CatalogueColumn("units_sold", "bigint", ""))},
            "fct_sales_daily.units_sold needs a type and a description",
        ),
    ],
)
def test_a_broken_rule_is_named_with_its_model(change: dict[str, Any], problem: str) -> None:
    (found, *others) = broken_rules([replace(SALES, **change)], OWNERS)
    assert problem in found
    assert others == []


def test_a_fact_and_a_measure_have_one_home_each() -> None:
    copied = replace(SALES, name="fct_revenue_daily")
    assert broken_rules([SALES, copied], OWNERS) == [
        "the fact `sale` has more than one home: fct_revenue_daily, fct_sales_daily",
        "the measure `units_sold` has more than one home: fct_revenue_daily, fct_sales_daily",
    ]


# The published contract ------------------------------------------------------------------------

AGREED = DatasetContract(1, {"demand_features": {"as_of": "date", "units_4w": "bigint"}})


@pytest.mark.parametrize(
    ("tables", "problems"),
    [
        ({"demand_features": {"as_of": "date", "units_4w": "bigint"}}, []),
        ({"demand_features": {"as_of": "date", "units_4w": "bigint", "new": "bigint"}}, []),
        ({"demand_features": {"as_of": "date"}}, ["demand_features.units_4w is gone"]),
        (
            {"demand_features": {"as_of": "date", "units_4w": "double"}},
            ["demand_features.units_4w was bigint and is now double"],
        ),
        ({}, ["demand_features is gone"]),
    ],
)
def test_only_what_somebody_reads_already_can_break(
    tables: dict[str, dict[str, str]], problems: list[str]
) -> None:
    assert breaking_changes(AGREED, tables) == problems


def test_a_contract_that_cannot_be_read_is_named(tmp_path: Path) -> None:
    path = tmp_path / "forecast_dataset.json"
    with pytest.raises(CatalogueError, match=r"forecast_dataset\.json: not a readable contract"):
        DatasetContract.load(path)
    path.write_text('{"tables": {}}', encoding="utf-8")
    with pytest.raises(CatalogueError, match="not a readable contract"):
        DatasetContract.load(path)


# The project itself ----------------------------------------------------------------------------


@pytest.fixture
def manifest(built: Chain) -> dict[str, Any]:
    """dbt's description of this project; a copy, since some tests change it."""
    copied: dict[str, Any] = json.loads(json.dumps(built.platform.warehouse.manifest))
    return copied


@pytest.fixture
def files(built: Chain, tmp_path: Path) -> CatalogueFiles:
    """Copies of the agreed contract and the page."""
    ours = built.platform.catalogue
    made = CatalogueFiles(tmp_path / "contract.json", tmp_path / "catalogue.md")
    made.contract.write_bytes(ours.contract.read_bytes())
    made.page.write_bytes(ours.page.read_bytes())
    return made


def column(manifest: dict[str, Any], name: str) -> dict[str, Any]:
    columns = manifest["nodes"]["model.axdemand.demand_features"]["columns"]
    found: dict[str, Any] = columns[name]
    return found


def test_the_project_keeps_its_own_rules(built: Chain) -> None:
    platform = built.platform
    check_catalogue(platform.warehouse.manifest, platform.catalogue)
    assert len(shared_models(platform.warehouse.manifest)) >= 14


def test_a_column_that_readers_rely_on_cannot_disappear(
    manifest: dict[str, Any], files: CatalogueFiles
) -> None:
    del manifest["nodes"]["model.axdemand.demand_features"]["columns"]["category_id"]
    with pytest.raises(CatalogueError, match=r"would break: demand_features\.category_id is gone"):
        check_catalogue(manifest, files)
    before = files.contract.read_bytes()
    with pytest.raises(CatalogueError, match="this would break whoever reads the dataset"):
        write_catalogue(manifest, files)
    assert files.contract.read_bytes() == before
    assert write_catalogue(manifest, files, new_version=True) == 2
    check_catalogue(manifest, files)


def test_a_new_column_is_agreed_without_a_new_version(
    manifest: dict[str, Any], files: CatalogueFiles
) -> None:
    columns = manifest["nodes"]["model.axdemand.demand_features"]["columns"]
    columns["shelf_metres"] = {**column(manifest, "stock_units"), "name": "shelf_metres"}
    with pytest.raises(CatalogueError, match="the published contract has new columns"):
        check_catalogue(manifest, files)
    assert write_catalogue(manifest, files) == 1
    assert "shelf_metres" in DatasetContract.load(files.contract).tables["demand_features"]
    check_catalogue(manifest, files)


def test_a_page_that_is_behind_the_project_is_found(
    manifest: dict[str, Any], files: CatalogueFiles
) -> None:
    column(manifest, "stock_units")["description"] = "Something else."
    with pytest.raises(CatalogueError, match=re.escape("catalogue.md is out of date")):
        check_catalogue(manifest, files)
    write_catalogue(manifest, files)
    assert "Something else." in files.page.read_text(encoding="utf-8")
    check_catalogue(manifest, files)


def test_nothing_is_written_while_a_rule_is_broken(
    manifest: dict[str, Any], files: CatalogueFiles
) -> None:
    column(manifest, "stock_units")["description"] = ""
    before = files.page.read_bytes()
    with pytest.raises(CatalogueError, match=r"demand_features\.stock_units needs a type"):
        write_catalogue(manifest, files)
    assert files.page.read_bytes() == before
