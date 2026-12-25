"""What the landing asks of Dynamics AX.

Big tables are read by their changes, as SQL Server change tracking gives them, rather than by
MODIFIEDDATETIME: AX leaves that column out of some tables, and a deleted row has no modification
time at all. Everything of one night belongs to the same moment.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Protocol

import pyarrow as pa
from pydantic import BaseModel, ConfigDict

from axdemand.contracts import Table

BATCH_ROWS = 100_000


class Position(BaseModel):
    """How far AX was read.

    The version numbers the moments and only ever grows, as long as the history stays the same: a
    database that is restored from a backup goes on from there with another history.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int
    history: str


class AxSnapshot(Protocol):
    """AX at one moment."""

    position: Position

    def kept_since(self, table: Table) -> int:
        """The version this table's record of changes begins at.

        `changes` is complete only for a later `since`. For this very version it may not be: when
        tracking is switched off and on again, what changed between is nowhere, and the version
        has not moved.
        """

    def rows(self, table: Table) -> pa.RecordBatchReader:
        """Every row of the table."""

    def changes(self, table: Table, since: int) -> pa.RecordBatchReader:
        """The rows changed after version `since`, once each, with `_op` I, U or D.

        A deleted row has its RECID and nothing else.
        """


class AxSource(Protocol):
    """A Dynamics AX database."""

    def check(self, tables: list[Table]) -> None:
        """Raise ContractError naming every table or column that is not as the contract says."""

    @contextmanager
    def snapshot(self) -> Iterator[AxSnapshot]:
        """Read AX as of now, unaffected by changes made meanwhile."""
        yield ...  # type: ignore[misc]  # a protocol has no body


def changes_schema(table: Table) -> pa.Schema:
    """What `changes` returns: the operation and the row, where only RECID is always there."""
    return pa.schema([pa.field("_op", pa.string()), *table.schema])
