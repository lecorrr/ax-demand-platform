"""The invented chain's AX on a real SQL Server: a stand-in with real tables and change tracking.

It is made and changed by an administrator. The platform reads it with a login of its own, which may
select and see change tracking, and nothing else.
"""

import json
import logging
from collections.abc import Iterator
from dataclasses import replace
from datetime import date
from itertools import groupby
from operator import itemgetter
from typing import Any

import duckdb

from axdemand.contracts import COMPANY, Table
from axdemand.errors import SimulationError
from axdemand.nights import ONE_DAY
from axdemand.simulator.replay import BEFORE_ALL, LAST_CHANGES, all_columns
from axdemand.simulator.world import World
from axdemand.sources.ax import BATCH_ROWS, SqlServerAx, SqlServerDatabase

log = logging.getLogger(__name__)

BULK_TIMEOUT_S = 300
PART_ROWS = 50_000


class AxStandIn:
    """Creates the database, loads it, and lets the chain's nights happen in it."""

    def __init__(self, world: World, tables: list[Table], admin: SqlServerDatabase) -> None:
        if not admin.name.isidentifier():
            raise SimulationError(f"not a plain database name: {admin.name!r}")
        self._world, self._tables, self._name = world, tables, admin.name
        self._ax = SqlServerAx(admin, COMPANY)
        self._master = SqlServerAx(replace(admin, name="master"), COMPANY)

    def build(self, reader: str, reader_password: str) -> None:
        """Make the database anew, as it is on the chain's present night, for this login to read."""
        # Asked first: without a chain to load, what is there stays.
        night = self._world.state().night
        self._create_database(reader, reader_password)
        with self._world.open_journal() as journal, self._ax.connect() as connection:
            cursor = connection.cursor()
            for table in self._tables:
                last = LAST_CHANGES.format(journal=f"j_{table.name}")
                rows = journal.sql(
                    f"select {all_columns(table)} from ({last}) where op <> 'D'",  # noqa: S608
                    params={"after": BEFORE_ALL, "now": night},
                ).to_arrow_reader(BATCH_ROWS)
                cursor.bulkcopy_arrow(
                    f"dbo.{table.name}", rows, batch_size=PART_ROWS, timeout=BULK_TIMEOUT_S,
                    table_lock=True,
                )  # fmt: skip
                log.info("stand-in AX: %s loaded", table.name)
            cursor.execute("insert into sim.reached (night) values (?)", (night,))
            connection.commit()

    def night(self) -> date | None:
        """The night the database has reached, or None when it was never loaded to the end."""
        with self._master.connect() as connection:
            cursor = connection.cursor()
            cursor.execute("select db_id(?)", (self._name,))
            if cursor.fetchone()[0] is None:
                return None
        with self._ax.connect() as connection:
            return _reached(connection.cursor())

    def _create_database(self, reader: str, reader_password: str) -> None:
        name = self._name
        with self._master.connect() as connection:
            connection.setautocommit(value=True)
            cursor = connection.cursor()
            cursor.execute("select db_id(?)", (name,))
            if cursor.fetchone()[0] is not None:
                _require_stand_in(cursor, name)
                cursor.execute(f"alter database [{name}] set single_user with rollback immediate")
                cursor.execute(f"drop database [{name}]")
            # AX in Ukraine usually runs on this collation: case and trailing spaces do not count.
            cursor.execute(f"create database [{name}] collate Cyrillic_General_CI_AS")
            cursor.execute(f"alter database [{name}] set recovery simple")
            cursor.execute(
                f"alter database [{name}] set change_tracking = on"
                " (change_retention = 3 days, auto_cleanup = on)"
            )
            cursor.execute(f"alter database [{name}] set allow_snapshot_isolation on")
            # A login takes no parameters, so the server quotes its name and its password.
            cursor.execute("select quotename(?), quotename(?, '''')", (reader, reader_password))
            login, password = cursor.fetchone()
            if login is None or password is None:
                raise SimulationError("a login's name and password have at most 128 characters")
            # It may serve another database on this server too, so it is changed and not dropped.
            # 15025: it is there already.
            cursor.execute(
                f"begin try create login {login} with password = {password}, check_policy = off;"
                " end try begin catch if error_number() <> 15025 throw; end catch;"
                f" alter login {login} with password = {password}"
            )
        with self._ax.connect() as connection:
            connection.setautocommit(value=True)
            cursor = connection.cursor()
            # Beside AX's own tables, and hidden from who reads them: how far the chain has got.
            cursor.execute("create schema sim")
            cursor.execute("create table sim.reached (night date not null)")
            cursor.execute(f"create user {login} for login {login}")
            for table in self._tables:
                for statement in _create_table(table, login):
                    cursor.execute(statement)

    def advance(
        self, journal: duckdb.DuckDBPyConnection, night: date, *, changes_are_lost: bool
    ) -> None:
        """Make the changes of one night in the order they happened, all or none of them.

        The database says how far it is, so a night that a killed process had brought here before
        it could say so is not made twice.
        """
        with self._ax.connect() as connection:
            cursor = connection.cursor()
            reached = _reached(cursor)
            if reached == night:
                return
            if reached != night - ONE_DAY:
                raise SimulationError(
                    f"the SQL Server database is of the night {reached}, and {night} comes next in"
                    " the chain: run `axd sim load-sqlserver`"
                )
            for table in self._tables:
                for operation, rows in _changes(journal, table, night):
                    if operation == "D":
                        # In one statement: an archive has millions of rows, and with one for each
                        # the server would need a lock for each and run out of memory.
                        cursor.execute(_deletion(table), (json.dumps([row[0] for row in rows]),))
                    else:
                        cursor.executemany(_statement(table, operation), rows)
                if changes_are_lost and table.load == "changes":
                    # What is left when the clean-up has run: no change is remembered.
                    cursor.execute(f"alter table dbo.[{table.name}] disable change_tracking")
                    cursor.execute(f"alter table dbo.[{table.name}] enable change_tracking")
            cursor.execute("update sim.reached set night = ?", (night,))
            connection.commit()


def _require_stand_in(cursor: Any, name: str) -> None:
    """Raise SimulationError if somebody else made this database. Its name may be AX's own.

    The mark comes before every table, so one that has nothing yet was cut short while it was made.
    """
    cursor.execute(
        f"select count(*), object_id('{name}.sim.reached')"  # noqa: S608
        f" from [{name}].sys.objects where is_ms_shipped = 0"
    )
    objects, mark = cursor.fetchone()
    if objects and mark is None:
        raise SimulationError(
            f"the database {name} was not made by axd and has {objects} tables and other objects in"
            " it, so it stays. Set AXD_AX_DATABASE to a name that is free"
        )


def _reached(cursor: Any) -> date | None:
    cursor.execute("select object_id('sim.reached')")
    if cursor.fetchone()[0] is None:
        return None
    cursor.execute("select max(night) from sim.reached")
    night: date | None = cursor.fetchone()[0]
    return night


def _create_table(table: Table, reader: str) -> Iterator[str]:
    columns = ", ".join(f"[{column.name}] {column.sql} not null" for column in table.columns)
    yield (
        f"create table dbo.[{table.name}] ({columns},"
        f" constraint [I_{table.name}_RECID] primary key (RECID))"
    )
    yield f"grant select on dbo.[{table.name}] to {reader}"
    if table.load == "changes":
        yield f"alter table dbo.[{table.name}] enable change_tracking"
        yield f"grant view change tracking on dbo.[{table.name}] to {reader}"


Rows = list[tuple[object, ...]]


def _changes(
    journal: duckdb.DuckDBPyConnection, table: Table, night: date
) -> Iterator[tuple[str, Rows]]:
    """A night's changes in parts: the first change of every row, then the second, and so on."""
    found = journal.execute(
        f"""
        select
            row_number() over (
                partition by RECID
                order by moment, case op when 'I' then 0 when 'U' then 1 else 2 end
            ) as round,
            op,
            {all_columns(table)}
        from j_{table.name}
        where night = $night
        order by round, op, RECID
        """,  # noqa: S608
        {"night": night},
    )
    recid = [column.name for column in table.columns].index("RECID")
    while part := found.fetchmany(PART_ROWS):
        for (_, operation), changes in groupby(part, key=itemgetter(0, 1)):
            rows = [change[2:] for change in changes]
            yield operation, [(row[recid],) for row in rows] if operation == "D" else rows


def _deletion(table: Table) -> str:
    """The statement that deletes rows; its parameter is a list of their RECIDs in JSON."""
    return (
        f"delete t from dbo.[{table.name}] as t"
        " inner join openjson(?) with (RECID bigint '$') as gone on gone.RECID = t.RECID"
    )


def _statement(table: Table, operation: str) -> str:
    """The statement that inserts or updates a row; its parameters are the row."""
    names = [f"[{column.name}]" for column in table.columns]
    if operation == "I":
        return (
            f"insert into dbo.[{table.name}] ({', '.join(names)})"  # noqa: S608
            f" values ({', '.join('?' for _ in names)})"
        )
    assignments = ", ".join(f"{name} = v.{name}" for name in names if name != "[RECID]")
    return (
        f"update t set {assignments} from dbo.[{table.name}] as t"  # noqa: S608
        f" inner join (values ({', '.join('?' for _ in names)})) as v ({', '.join(names)})"
        " on v.RECID = t.RECID"
    )
