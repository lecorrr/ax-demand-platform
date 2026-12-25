"""What the platform expects of its sources.

`ax.toml` lists the tables of Dynamics AX with their columns. The landing, the stand-in database
and the tests all take the tables from here, so a column is named in one place.
"""

import tomllib
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from typing import Literal

import pyarrow as pa

from axdemand.errors import ContractError

Load = Literal["full", "changes"]

# AX leaves an empty date as the first of January 1900.
EMPTY_DATE = "1900-01-01"
COMPANY = "ua01"
PARTITION = 5637144576

_ARROW_TYPES = {
    "int": pa.int32(),
    "bigint": pa.int64(),
    "numeric": pa.decimal128(32, 16),
    "datetime": pa.timestamp("us"),
}
_SQL_TYPES = {
    "int": "int",
    "bigint": "bigint",
    "numeric": "numeric(32,16)",
    "datetime": "datetime",
}
_SYSTEM_COLUMNS = {"RECID": "bigint", "RECVERSION": "int", "PARTITION": "bigint"}


@dataclass(frozen=True)
class Column:
    """A column of a source table; `kind` is a type of the contract, such as `text:20`."""

    name: str
    kind: str

    def __post_init__(self) -> None:
        if self.kind not in _ARROW_TYPES and not self._is_text():
            raise ContractError(f"column {self.name}: unknown type {self.kind!r}")

    def _is_text(self) -> bool:
        base, _, length = self.kind.partition(":")
        return base == "text" and length.isdigit()

    @property
    def max_length(self) -> int | None:
        """How many characters fit into a text column; None for every other type."""
        return int(self.kind.partition(":")[2]) if self._is_text() else None

    @property
    def arrow(self) -> pa.DataType:
        return pa.string() if self._is_text() else _ARROW_TYPES[self.kind]

    @property
    def sql(self) -> str:
        """The column's type on SQL Server."""
        if self.max_length is not None:
            return f"nvarchar({self.max_length})"
        return _SQL_TYPES[self.kind]


@dataclass(frozen=True)
class Table:
    """A source table, how it is loaded and the columns the platform reads."""

    name: str
    load: Load
    about: str
    columns: tuple[Column, ...]

    @property
    def schema(self) -> pa.Schema:
        return pa.schema([pa.field(column.name, column.arrow) for column in self.columns])

    @property
    def is_shared(self) -> bool:
        """Whether the companies in AX have this table in common."""
        return all(column.name != "DATAAREAID" for column in self.columns)


def parse_table(name: str, entry: dict[str, object]) -> Table:
    """One entry of ax.toml. Raises ContractError when it does not say what is needed."""
    unknown = entry.keys() - {"load", "about", "columns", "shared"}
    if unknown:
        raise ContractError(f"ax.toml, {name}: unknown keys {sorted(unknown)}")
    load, columns = entry.get("load"), entry.get("columns")
    if load not in {"full", "changes"} or not isinstance(columns, dict):
        raise ContractError(f"ax.toml, {name}: needs load = full or changes, and columns")
    system = dict(_SYSTEM_COLUMNS)
    if not entry.get("shared", False):
        system["DATAAREAID"] = "text:4"
    return Table(
        name=name,
        load="full" if load == "full" else "changes",
        about=str(entry.get("about", "")),
        columns=tuple(Column(key, str(kind)) for key, kind in {**system, **columns}.items()),
    )


@cache
def ax_tables() -> dict[str, Table]:
    """The tables of AX the platform reads, by name, in the order they are listed."""
    text = files(__package__).joinpath("ax.toml").read_text(encoding="utf-8")
    return {name: parse_table(name, entry) for name, entry in tomllib.loads(text).items()}
