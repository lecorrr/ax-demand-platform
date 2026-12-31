"""The same nights built in two warehouses: every row that one has and the other has not."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any

import duckdb

from axdemand.errors import WarehouseError
from axdemand.warehouse import Warehouse

# BigQuery hands out some ten thousand rows of a table in a second.
AT_A_TIME = 8


@dataclass(frozen=True)
class Comparison:
    """A table in both. A row that is twice in one of them has to be twice in the other."""

    table: str
    rows: int
    only_here: list[tuple[Any, ...]]
    only_there: list[tuple[Any, ...]]

    @property
    def is_same(self) -> bool:
        return not self.only_here and not self.only_there


def compare(here: Warehouse, there: Warehouse) -> Iterator[Comparison]:
    """Every table of the project, each as soon as it is compared. `here` is a DuckDB file.

    A view is left out: it has no rows of its own, and what it says is in the tables made of it.
    """
    tables = sorted(
        node["name"]
        for node in here.manifest["nodes"].values()
        if node["resource_type"] == "model" and node["config"]["materialized"] != "view"
    )
    pool = ThreadPoolExecutor(AT_A_TIME)
    try:
        for done in as_completed([pool.submit(_compared, here, there, name) for name in tables]):
            yield done.result()
    finally:
        pool.shutdown(cancel_futures=True)


def _compared(here: Warehouse, there: Warehouse, table: str) -> Comparison:
    with there.read(table) as connection:
        connection.execute(f"attach '{here.database}' as here (read_only)")
        return _differences(connection, table)


def _differences(connection: duckdb.DuckDBPyConnection, table: str) -> Comparison:
    ours, theirs = f"here.main.{table}", f"main.{table}"
    columns, others = (
        [column for column, *_ in connection.sql(f"describe {name}").fetchall()]
        for name in (ours, theirs)
    )
    if sorted(columns) != sorted(others):
        raise WarehouseError(f"{table} has the columns {columns} in one and {others} in the other")
    names = ", ".join(columns)
    here = connection.sql(f"select {names} from {ours}")  # noqa: S608  # dbt's own names
    there = connection.sql(f"select {names} from {theirs}")  # noqa: S608
    # One missing row would be enough to know, and a few say more.
    return Comparison(
        table=table,
        rows=len(here),
        only_here=here.except_(there).order("all").fetchall(),
        only_there=there.except_(here).order("all").fetchall(),
    )
