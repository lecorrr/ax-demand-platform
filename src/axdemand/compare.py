"""The same nights built in two warehouses: every row that one has and the other has not."""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import duckdb

from axdemand.errors import WarehouseError
from axdemand.warehouse import Warehouse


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
    """Every table of the project, one after the other. `here` is a DuckDB file."""
    nodes = here.manifest["nodes"].values()
    for table in sorted(node["name"] for node in nodes if node["resource_type"] == "model"):
        with there.read(table) as connection:
            connection.execute(f"attach '{here.database}' as here (read_only)")
            yield _compared(connection, table)


def _compared(connection: duckdb.DuckDBPyConnection, table: str) -> Comparison:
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
