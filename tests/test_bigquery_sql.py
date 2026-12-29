"""What BigQuery takes badly in the SQL of our models, and its emulator does not say.

The emulator has the parser that Google publishes, and not what plans the queries.
"""

from typing import Any

import pytest
import sqlglot
from sqlglot import exp


def test_the_tables_of_days_are_in_partitions_by_month(described: dict[str, Any]) -> None:
    """One query may fill 4,000 partitions, and a chain with a long history has more days."""
    models = [n for n in described["nodes"].values() if n["resource_type"] == "model"]
    laid_out = {node["name"]: node["config"].get("partition_by") for node in models}
    by_month = {"field": "business_day", "data_type": "date", "granularity": "month"}
    assert {name: how for name, how in laid_out.items() if how} == dict.fromkeys(
        ["fct_sales_daily", "fct_stock_daily", "int_stock_day_versions"], by_month
    )


@pytest.fixture(scope="module")
def queries(described: dict[str, Any]) -> dict[str, exp.Expr]:
    """Every query of a build by the name of its model or test."""
    return {
        node["name"]: sqlglot.parse_one(node["compiled_code"], read="bigquery")
        for node in described["nodes"].values()
        if node["resource_type"] in {"model", "test"}
    }


def test_every_outer_join_has_something_equal_on_both_sides(
    queries: dict[str, exp.Expr],
) -> None:
    joins = [(name, join) for name, query in queries.items() for join in query.find_all(exp.Join)]
    outer = [(name, join) for name, join in joins if join.side]
    assert len(outer) > 30
    assert [(name, join.sql()) for name, join in outer if not _is_by_equality(join)] == []
    on_a_span = sqlglot.parse_one("select 1 from a left join b on a.day between b.first and b.last")
    assert not _is_by_equality(on_a_span.args["joins"][0])


def _is_by_equality(join: exp.Join) -> bool:
    condition = join.args["on"]
    parts = condition.flatten() if isinstance(condition, exp.And) else [condition]
    sides = [
        [{column.table for column in side.find_all(exp.Column)} for side in (part.left, part.right)]
        for part in parts
        if isinstance(part, exp.EQ)
    ]
    joined = join.alias_or_name
    return any(all(pair) and (joined in pair[0]) != (joined in pair[1]) for pair in sides)


def test_no_join_asks_a_third_table_for_its_condition(queries: dict[str, exp.Expr]) -> None:
    conditions = [
        (name, join.args["on"])
        for name, query in queries.items()
        for join in query.find_all(exp.Join)
        if join.args.get("on")
    ]
    assert len(conditions) > 60
    assert [(name, on.sql()) for name, on in conditions if on.find(exp.Select)] == []


def test_every_trim_says_what_it_takes_off(queries: dict[str, exp.Expr]) -> None:
    """Left to themselves both take off spaces, and BigQuery tabs and line breaks too."""
    trims = [(name, trim) for name, query in queries.items() for trim in query.find_all(exp.Trim)]
    assert len(trims) > 30
    assert [(name, trim.sql()) for name, trim in trims if not trim.expression] == []


def test_no_cast_says_how_many_digits_a_type_has(queries: dict[str, exp.Expr]) -> None:
    """BigQuery has numeric(18, 2) for the columns of a table, and casts to numeric alone."""
    casts = [(name, cast) for name, query in queries.items() for cast in query.find_all(exp.Cast)]
    assert len(casts) > 200
    assert [(name, cast.sql()) for name, cast in casts if cast.to.expressions] == []


def test_no_query_grows_until_it_cannot_be_planned(queries: dict[str, exp.Expr]) -> None:
    """A CTE is worked out anew wherever it is used, so a few can come to hundreds of reads."""
    assert {name: _reads(query) for name, query in queries.items() if _reads(query) > 50} == {}
    growing = "with a as (select * from t), b as (select * from a join a as c using (x))"
    assert _reads(sqlglot.parse_one(f"{growing} select * from b cross join b as d")) == 4


def _reads(query: exp.Expr) -> int:
    """How often it reads a table."""
    behind: dict[str, int] = {}

    def count(part: exp.Expr) -> int:
        return sum(behind.get(table.name, 1) for table in part.find_all(exp.Table))

    body = query.copy()
    ctes = body.args.pop("with_", None)
    for cte in ctes.expressions if ctes else []:
        behind[cte.alias] = count(cte.this)
    return count(body)
