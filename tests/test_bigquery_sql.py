"""What BigQuery takes badly in the SQL of our models, and its emulator does not say.

The emulator has the parser that Google publishes, and not what plans the queries.
"""

from typing import Any


def test_the_tables_of_days_are_in_partitions_by_month(described: dict[str, Any]) -> None:
    """One query may fill 4,000 partitions, and a chain with a long history has more days."""
    models = [n for n in described["nodes"].values() if n["resource_type"] == "model"]
    laid_out = {node["name"]: node["config"].get("partition_by") for node in models}
    by_month = {"field": "business_day", "data_type": "date", "granularity": "month"}
    assert {name: how for name, how in laid_out.items() if how} == dict.fromkeys(
        ["fct_sales_daily", "fct_stock_daily", "int_stock_day_versions"], by_month
    )
