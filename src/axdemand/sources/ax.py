"""Reading Dynamics AX on SQL Server.

Big tables are read through SQL Server change tracking rather than by MODIFIEDDATETIME: AX leaves
that column out of some tables, and a deleted row has no modification time at all. Everything of
one night is read in one snapshot transaction, so the ledger and the balance beside it belong to
the same moment. AX keeps all companies in the same tables; only the rows of one are read.
"""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Protocol

import mssql_python
import pyarrow as pa
from pydantic import BaseModel, ConfigDict

from axdemand.contracts import Column, Table
from axdemand.errors import ContractError, SourceError

log = logging.getLogger(__name__)

BATCH_ROWS = 100_000
LOGIN_TIMEOUT_S = 30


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


def _quoted(value: str) -> str:
    """A value of a connection string, so that it cannot end early or add a keyword."""
    return "{" + value.replace("}", "}}") + "}"


@dataclass(frozen=True)
class SqlServerDatabase:
    """Where a database is, and the login that opens it."""

    server: str
    port: int
    name: str
    user: str
    password: str = field(repr=False)
    trust_certificate: bool = False

    @property
    def connection_string(self) -> str:
        """How the driver is told where to connect. Encryption is always on."""
        parts = {
            "Server": f"{self.server},{self.port}",
            "Database": _quoted(self.name),
            "UID": _quoted(self.user),
            "PWD": _quoted(self.password),
            "Encrypt": "yes",
            "TrustServerCertificate": "yes" if self.trust_certificate else "no",
        }
        return ";".join(f"{key}={value}" for key, value in parts.items())


class SqlServerAx:
    """AX on SQL Server, with change tracking and snapshot isolation allowed on the database."""

    def __init__(self, database: SqlServerDatabase, company: str, timeout_s: int = 600) -> None:
        self._database = database
        self._company = company
        self._timeout_s = timeout_s

    @contextmanager
    def connect(self) -> Iterator[Any]:
        """A connection that is closed whatever happens; every statement on it has a timeout."""
        try:
            connection = mssql_python.connect(
                self._database.connection_string, timeout=LOGIN_TIMEOUT_S
            )
        except mssql_python.Error as error:
            raise SourceError(f"cannot connect to the AX database: {error}") from error
        # The timeout above ends with the login. This one is for each statement.
        connection.timeout = self._timeout_s
        try:
            yield connection
        except mssql_python.Error as error:
            raise SourceError(f"reading AX failed: {error}") from error
        finally:
            _close(connection)

    def check(self, tables: list[Table]) -> None:
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                "select TABLE_NAME, COLUMN_NAME, DATA_TYPE, NUMERIC_PRECISION, NUMERIC_SCALE"
                " from INFORMATION_SCHEMA.COLUMNS where TABLE_SCHEMA = 'dbo'"
            )
            found: dict[str, dict[str, str]] = {}
            for table, column, kind, precision, scale in cursor.fetchall():
                name = f"numeric({precision},{scale})" if kind in {"numeric", "decimal"} else kind
                found.setdefault(table.upper(), {})[column.upper()] = name
            cursor.execute(
                "select object_name(object_id) from sys.change_tracking_tables"
                " where object_schema_name(object_id) = 'dbo'"
            )
            tracked = {row[0].upper() for row in cursor.fetchall()}
        problems = [
            problem
            for table in tables
            for problem in _differences(
                table, found.get(table.name), is_tracked=table.name in tracked
            )
        ]
        if problems:
            raise ContractError("AX is not as contracts/ax.toml says: " + "; ".join(problems))
        self._check_company()

    def _check_company(self) -> None:
        """A misspelt company would land nothing at all, and call it a success."""
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute("select DATAAREAID from dbo.INVENTTABLE group by DATAAREAID")
            companies = {row[0] for row in cursor.fetchall()}
        if self._company.casefold() not in {name.casefold() for name in companies}:
            raise ContractError(
                f"AX has no items of the company {self._company!r}, only of:"
                f" {', '.join(sorted(companies)) or 'nobody'}. Set AXD_AX_COMPANY"
            )

    @contextmanager
    def snapshot(self) -> Iterator["SqlServerSnapshot"]:
        with self.connect() as connection:
            cursor = connection.cursor()
            # The level holds for transactions begun after it, and with autocommit off the driver
            # would begin one for this very statement.
            connection.setautocommit(value=True)
            # Asked before the snapshot begins: it is metadata of `master`, and a snapshot fails if
            # somebody creates a database meanwhile. No restore can slip in, it needs us gone.
            history = _history(cursor)
            cursor.execute("set transaction isolation level snapshot")
            connection.setautocommit(value=False)
            cursor.execute("select change_tracking_current_version()")
            version = cursor.fetchone()[0]
            if version is None:
                raise SourceError("change tracking is off for the AX database")
            position = Position(version=int(version), history=history)
            yield SqlServerSnapshot(connection, self._company, position)
            connection.rollback()


class SqlServerSnapshot:
    """One snapshot transaction on SQL Server."""

    def __init__(self, connection: Any, company: str, position: Position) -> None:
        self._connection = connection
        self._company = company
        self.position = position

    def kept_since(self, table: Table) -> int:
        cursor = self._connection.cursor()
        cursor.execute(
            "select change_tracking_min_valid_version(object_id(?))", (f"dbo.{table.name}",)
        )
        version = cursor.fetchone()[0]
        if version is None:
            raise SourceError(f"change tracking is off for {table.name}")
        return int(version)

    def rows(self, table: Table) -> pa.RecordBatchReader:
        columns = ", ".join(f"[{column.name}]" for column in table.columns)
        # Table and column names come from the contract, never from outside.
        statement = f"select {columns} from dbo.[{table.name}]"  # noqa: S608
        if table.is_shared:
            return self._read(statement, (), table.schema)
        return self._read(f"{statement} where DATAAREAID = ?", (self._company,), table.schema)

    def changes(self, table: Table, since: int) -> pa.RecordBatchReader:
        columns = ", ".join(
            f"t.[{column.name}]" for column in table.columns if column.name != "RECID"
        )
        statement = (
            f"select c.SYS_CHANGE_OPERATION as _op, c.RECID, {columns}"  # noqa: S608
            f" from changetable(changes dbo.[{table.name}], ?) as c"
            f" left join dbo.[{table.name}] as t on t.RECID = c.RECID"
        )
        if table.is_shared:
            return self._read(statement, (since,), changes_schema(table))
        # Nobody knows any more whose row a deleted one was. One we never had deletes nothing.
        statement += " where c.SYS_CHANGE_OPERATION = 'D' or t.DATAAREAID = ?"
        return self._read(statement, (since, self._company), changes_schema(table))

    def _read(
        self, statement: str, values: tuple[object, ...], schema: pa.Schema
    ) -> pa.RecordBatchReader:
        cursor = self._connection.cursor()
        cursor.execute(statement, values)
        found = cursor.arrow_reader(batch_size=BATCH_ROWS)
        return pa.RecordBatchReader.from_batches(
            schema, (_as_schema(batch, schema) for batch in found)
        )


def _close(connection: Any) -> None:
    """What was read is read, and what went wrong before is worth more than a trouble in here."""
    try:
        connection.close()
    except mssql_python.Error as error:
        log.warning("the connection to AX could not be closed: %s", error)


def _history(cursor: Any) -> str:
    """The recovery fork of the database: SQL Server starts a new one with every restore."""
    cursor.execute(
        "select convert(varchar(36), recovery_fork_guid) from sys.database_recovery_status"
        " where database_id = db_id()"
    )
    row = cursor.fetchone()
    if row is None or row[0] is None:
        raise SourceError(
            "cannot see the recovery fork of the AX database, so a restore from a backup would go"
            " unnoticed: the login needs to see its own database in sys.database_recovery_status"
        )
    return str(row[0])


def _as_schema(batch: pa.RecordBatch, schema: pa.Schema) -> pa.RecordBatch:
    """The driver's batch in the contract's column order and types; a cast that loses data fails."""
    return pa.RecordBatch.from_arrays(
        [batch.column(field.name).cast(field.type) for field in schema], schema=schema
    )


def _differences(table: Table, found: dict[str, str] | None, *, is_tracked: bool) -> list[str]:
    if found is None:
        return [f"{table.name} is missing, or this login may not read it"]
    problems = []
    for column in table.columns:
        kind = found.get(column.name)
        if kind is None:
            problems.append(f"{table.name}.{column.name} is missing")
        elif not _fits(column, kind):
            problems.append(f"{table.name}.{column.name} is {kind}, not {column.sql}")
    if table.load == "changes" and not is_tracked:
        problems.append(f"{table.name} has no change tracking")
    return problems


def _fits(column: Column, kind: str) -> bool:
    """Whether a database type can be read as the contract's. Text may be longer or shorter."""
    if column.sql.startswith("nvarchar"):
        return kind in {"nvarchar", "varchar", "nchar", "char"}
    return kind == column.sql
