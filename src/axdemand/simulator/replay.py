"""AX without SQL Server: the journal, read as change tracking would show it.

The same tests run against this and against a real SQL Server, see tests/test_ax_source.py.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta

import duckdb
import pyarrow as pa

from axdemand.contracts import COMPANY, PARTITION, Table
from axdemand.nights import Clock, tonight
from axdemand.simulator.world import World
from axdemand.sources.ax import BATCH_ROWS, Position, changes_schema

DAY_ZERO = date(2020, 1, 1)

# The last change of every row between two nights: after the first, up to and including the second.
LAST_CHANGES = """
    select *
    from {journal}
    where night > $after and night <= $now
    qualify row_number() over (
        partition by RECID
        order by night desc, moment desc, case op when 'I' then 0 when 'U' then 1 else 2 end desc
    ) = 1
"""
BEFORE_ALL = date(1900, 1, 1)


def version_of(night: date) -> int:
    """Nights as change-tracking versions: any numbering that grows will do."""
    return (night - DAY_ZERO).days


class ReplayAx:
    """The invented chain's AX as of the clock's night."""

    def __init__(self, world: World, clock: Clock) -> None:
        self._world = world
        self._clock = clock

    def check(self, tables: list[Table]) -> None:
        """The journal is made from the same contract, so there is nothing to differ."""

    @contextmanager
    def snapshot(self) -> Iterator["ReplaySnapshot"]:
        night = tonight(self._clock.now())
        kept_since = version_of(night) if self._world.state().changes_are_lost else 0
        with self._world.open_journal() as connection:
            yield ReplaySnapshot(connection, night, kept_since)


class ReplaySnapshot:
    """The journal read up to one night."""

    def __init__(
        self, connection: duckdb.DuckDBPyConnection, night: date, kept_since: int = 0
    ) -> None:
        self._connection = connection
        self._night = night
        self._kept_since = kept_since
        self.position = Position(version=version_of(night), history="replay")

    def kept_since(self, table: Table) -> int:
        """The same for every table."""
        return self._kept_since

    def rows(self, table: Table) -> pa.RecordBatchReader:
        last = LAST_CHANGES.format(journal=f"j_{table.name}")
        statement = f"select {all_columns(table)} from ({last}) where op <> 'D'"  # noqa: S608
        return self._read(statement, {"after": BEFORE_ALL, "now": self._night}, table.schema)

    def changes(self, table: Table, since: int) -> pa.RecordBatchReader:
        journal = f"j_{table.name}"
        columns = ", ".join(
            f"case when op <> 'D' then {expression(column.name)} end as {column.name}"
            for column in table.columns
            if column.name != "RECID"
        )
        statement = f"""
            with newest as ({LAST_CHANGES.format(journal=journal)}),
            known as (select distinct RECID from {journal} where night <= $after)
            select
                case when op = 'D' then 'D' when known.RECID is null then 'I' else 'U' end as _op,
                newest.RECID, {columns}
            from newest left join known on known.RECID = newest.RECID
        """  # noqa: S608
        after = DAY_ZERO + timedelta(days=since)
        return self._read(statement, {"after": after, "now": self._night}, changes_schema(table))

    def _read(
        self, statement: str, values: dict[str, object], schema: pa.Schema
    ) -> pa.RecordBatchReader:
        found = self._connection.sql(statement, params=values).to_arrow_reader(BATCH_ROWS)
        return pa.RecordBatchReader.from_batches(
            schema,
            (
                pa.RecordBatch.from_arrays(
                    [batch.column(field.name).cast(field.type) for field in schema], schema=schema
                )
                for batch in found
            ),
        )


def expression(name: str) -> str:
    """The journal leaves out the two columns that are the same in every row."""
    constants = {"PARTITION": str(PARTITION), "DATAAREAID": f"'{COMPANY}'"}
    return constants.get(name, name)


def all_columns(table: Table) -> str:
    """A select list with every column of the contract."""
    return ", ".join(f"{expression(column.name)} as {column.name}" for column in table.columns)
