"""The catalogue's rules: each is broken once here, and the project itself keeps them all."""

from dataclasses import replace
from typing import Any

import pytest
from support import Chain

from axdemand.catalogue import (
    CatalogueColumn,
    Model,
    broken_rules,
    shared_models,
)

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


# The project itself ----------------------------------------------------------------------------


def test_the_project_keeps_its_own_rules(built: Chain) -> None:
    manifest = built.platform.warehouse.manifest
    models = shared_models(manifest)
    assert broken_rules(models, [group["name"] for group in manifest["groups"].values()]) == []
    assert len(models) >= 14
