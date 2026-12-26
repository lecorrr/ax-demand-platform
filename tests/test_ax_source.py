"""One contract for two sources of AX: a real SQL Server, and the replay that stands in for it.

Whatever holds for one must hold for the other, so the tests that use the replay say something
about the real thing.
"""

import os
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Any

import mssql_python
import pytest
from hypothesis import given
from hypothesis import strategies as st
from support import Chain, service

from axdemand.contracts import COMPANY, Column, Table, ax_tables
from axdemand.errors import ContractError, SimulationError, SourceError
from axdemand.simulator import sqlserver
from axdemand.simulator.faults import FAULTS, begin_next_night
from axdemand.simulator.replay import ReplayAx
from axdemand.simulator.sqlserver import AxStandIn
from axdemand.simulator.world import World
from axdemand.sources.ax import AxSnapshot, AxSource, SqlServerAx, SqlServerDatabase

TABLES = list(ax_tables().values())
TRACKED = [table for table in TABLES if table.load == "changes"]
# Every worker of pytest-xdist has a database and a login of its own.
DATABASE = f"AxTest_{os.environ.get('PYTEST_XDIST_WORKER', 'alone')}"
READER = f"{DATABASE}_reader"
# Of a login that is made for the test, with everything a connection string could trip over.
READER_PASSWORD = 'Reader-{Only}-5521;"'  # noqa: S105
# In this chain AX deletes a row on the 14th: a web order that was cancelled.
BEFORE_DELETIONS = date(2026, 3, 12)


@dataclass
class Ax:
    """A source of AX, and a way to let its next night happen."""

    source: AxSource
    world: World
    stand_in: AxStandIn | None

    def next_night(self, fault: str | None = None) -> date:
        begin_next_night(self.world, fault, self.stand_in)
        return self.world.state().night


def _admin(database: str = DATABASE) -> SqlServerDatabase:
    host, _, port = service("AXD_TEST_SQLSERVER", "a real SQL Server").partition(":")
    password = os.environ.get("AXD_TEST_SQLSERVER_PASSWORD", "")
    return SqlServerDatabase(
        host, int(port or 1433), database, "sa", password, trust_certificate=True
    )


def _on_sql_server(world: World) -> Ax:
    stand_in = AxStandIn(world, TABLES, _admin())
    stand_in.build(READER, READER_PASSWORD)
    return Ax(_reader(), world, stand_in)


def _reader(
    password: str = READER_PASSWORD, company: str = COMPANY, timeout_s: int = 60
) -> SqlServerAx:
    return SqlServerAx(replace(_admin(), user=READER, password=password), company, timeout_s)


def _administer(database: str, *statements: str) -> None:
    """Do what only the administrator of the server may."""
    with SqlServerAx(_admin(database), COMPANY).connect() as connection:
        connection.setautocommit(value=True)
        for statement in statements:
            cursor = connection.cursor()
            cursor.execute(statement)
            while cursor.nextset():  # a backup is over when it has said everything
                pass


@pytest.fixture(
    params=["replay", pytest.param("sqlserver", marks=pytest.mark.sqlserver)],
)
def ax(request: pytest.FixtureRequest, chain: Chain, monkeypatch: pytest.MonkeyPatch) -> Ax:
    platform = chain.platform
    if request.param == "replay":
        return Ax(ReplayAx(platform.world, platform.clock), platform.world, None)
    # A night of this chain is written in parts too.
    monkeypatch.setattr(sqlserver, "PART_ROWS", 100)
    return _on_sql_server(platform.world)


def rows_of(snapshot: AxSnapshot, table: Table) -> dict[int, tuple[Any, ...]]:
    """The whole table by RECID."""
    found = snapshot.rows(table).read_all()
    assert found.schema == table.schema
    rows = {row["RECID"]: tuple(row.values()) for row in found.to_pylist()}
    assert len(rows) == found.num_rows, f"{table.name}: a RECID is there twice"
    return rows


def apply(changes: list[dict[str, Any]], rows: dict[int, tuple[Any, ...]], table: Table) -> None:
    """Make the changes in rows that were read before."""
    for change in changes:
        number, operation = change["RECID"], change.pop("_op")
        assert (number in rows) == (operation != "I"), f"{table.name}: {operation} {change}"
        if operation == "D":
            assert set(change.values()) == {number, None}, "a deleted row has only its RECID"
            del rows[number]
        else:
            rows[number] = tuple(change[column.name] for column in table.columns)


def test_yesterday_and_the_changes_since_make_today(ax: Ax) -> None:
    """The promise the lake rests on: nothing is lost, doubled or late between two landings."""
    while ax.next_night() < BEFORE_DELETIONS:
        pass
    with ax.source.snapshot() as snapshot:
        rows = {table.name: rows_of(snapshot, table) for table in TRACKED}
        since = snapshot.position.version
    operations: set[str] = set()
    for fault in (None, None, "archived-papers"):
        ax.next_night(fault)
        with ax.source.snapshot() as snapshot:
            assert snapshot.position.version > since
            for table in TRACKED:
                assert snapshot.kept_since(table) < since
                changes = snapshot.changes(table, since).read_all().to_pylist()
                operations |= {change["_op"] for change in changes}
                apply(changes, rows[table.name], table)
                assert rows[table.name] == rows_of(snapshot, table), table.name
            since = snapshot.position.version
    assert operations == {"I", "U", "D"}, "the nights must show every kind of change"


def test_nothing_has_changed_since_now(ax: Ax) -> None:
    with ax.source.snapshot() as snapshot:
        for table in TRACKED:
            assert snapshot.changes(table, snapshot.position.version).read_all().num_rows == 0


def test_what_happens_while_it_is_read_is_left_for_the_next_night(ax: Ax) -> None:
    trans = ax_tables()["INVENTTRANS"]
    with ax.source.snapshot() as snapshot:
        version, before = snapshot.position.version, rows_of(snapshot, trans)
        ax.next_night()
        assert rows_of(snapshot, trans) == before
    with ax.source.snapshot() as snapshot:
        assert snapshot.changes(trans, version).read_all().num_rows > 0


def test_a_source_that_forgot_its_changes_says_so(ax: Ax) -> None:
    with ax.source.snapshot() as snapshot:
        since = snapshot.position.version
    ax.next_night("lost-changes")
    with ax.source.snapshot() as snapshot:
        for table in TRACKED:
            assert snapshot.kept_since(table) >= since, "so the changes since then are not all"


def test_a_database_as_the_contract_says_is_accepted(ax: Ax) -> None:
    ax.source.check(TABLES)


# Only a real SQL Server can be wrong in these ways ----------------------------------------------


@pytest.fixture
def served(chain: Chain) -> Ax:
    return _on_sql_server(chain.platform.world)


@pytest.mark.sqlserver
def test_the_replay_shows_what_sql_server_shows(served: Ax, chain: Chain) -> None:
    """On the first night, on an ordinary one, and with every trouble the chain can have."""
    replay = ReplayAx(served.world, chain.platform.clock)
    # A code can be wrong on a night with purchases or transfers, and the fourth is one.
    others = sorted(FAULTS.keys() - {"unknown-code"})
    for number, fault in enumerate((None, None, None, "unknown-code", *others)):
        if number:
            served.next_night(fault)
        with served.source.snapshot() as real, replay.snapshot() as fake:
            for table in TABLES:
                assert rows_of(real, table) == rows_of(fake, table), (fault, table.name)


@pytest.mark.sqlserver
def test_a_night_that_the_server_has_seen_already_is_not_made_twice(served: Ax) -> None:
    """The process that made it was killed before the chain had heard of it."""
    assert served.stand_in is not None
    state = served.world.state()
    tonight = served.next_night()
    trans = ax_tables()["INVENTTRANS"]
    with served.source.snapshot() as snapshot:
        version, rows = snapshot.position.version, rows_of(snapshot, trans)
    served.world.save_state(state)
    assert served.stand_in.night() == tonight, "one ahead of the chain"
    assert served.next_night() == tonight
    with served.source.snapshot() as snapshot:
        assert (snapshot.position.version, rows_of(snapshot, trans)) == (version, rows)


@pytest.fixture
def beside(chain: Chain) -> Iterator[AxStandIn]:
    """A stand-in whose database is there already, and is empty."""
    name = f"{DATABASE}_beside"
    drop = (
        # A connection that was closed is kept for the next one, and would hold the database.
        f"if db_id('{name}') is not null"
        f" alter database {name} set single_user with rollback immediate",
        f"drop database if exists {name}",
    )
    _administer("master", *drop, f"create database {name}")
    yield AxStandIn(chain.platform.world, TABLES, _admin(name))
    _administer("master", *drop)


@pytest.mark.sqlserver
def test_a_database_that_somebody_else_made_is_not_replaced(beside: AxStandIn) -> None:
    """AX_DATABASE is called like the real one unless somebody sets it."""
    name = f"{DATABASE}_beside"
    _administer(name, "create view dbo.CUSTOMERS as select 1 as RECID")
    said = f"^the database {name} was not made by axd and has 1 tables and other objects in it, so"
    with pytest.raises(SimulationError, match=said):
        beside.build(READER, READER_PASSWORD)
    _administer(name, "drop view dbo.CUSTOMERS")  # fails when it is gone


@pytest.mark.sqlserver
def test_a_database_whose_making_was_cut_short_is_made_anew(beside: AxStandIn) -> None:
    name = f"{DATABASE}_beside"
    beside.build(READER, READER_PASSWORD)
    _administer(name, "delete from sim.reached", "drop table dbo.INVENTSUM")
    assert beside.night() is None
    beside.build(READER, READER_PASSWORD)
    assert beside.night() == date(2026, 3, 2)


@pytest.mark.sqlserver
def test_without_a_chain_to_load_the_database_stays(
    beside: AxStandIn, chain: Chain, tmp_path: Path
) -> None:
    beside.build(READER, READER_PASSWORD)
    nowhere = AxStandIn(World(tmp_path / "none"), TABLES, _admin(f"{DATABASE}_beside"))
    with pytest.raises(SimulationError, match="no invented chain in"):
        nowhere.build(READER, READER_PASSWORD)
    assert beside.night() == chain.platform.night


@pytest.mark.sqlserver
def test_everything_that_differs_from_the_contract_is_named(served: Ax) -> None:
    trans, items = ax_tables()["INVENTTRANS"], ax_tables()["INVENTTABLE"]
    wrong = [
        replace(trans, columns=(*trans.columns, Column("QTYSETTLED", "numeric"))),
        replace(items, columns=(replace(items.columns[0], kind="numeric"),), load="changes"),
        replace(items, name="ECORESPRODUCT"),
    ]
    with pytest.raises(ContractError) as caught:
        served.source.check(wrong)
    assert str(caught.value) == (
        "AX is not as contracts/ax.toml says: INVENTTRANS.QTYSETTLED is missing;"
        " INVENTTABLE.RECID is bigint, not numeric(32,16);"
        " INVENTTABLE has no change tracking; ECORESPRODUCT is missing, or this login may"
        " not read it"
    )


@pytest.mark.sqlserver
def test_the_rows_of_other_companies_stay_out(served: Ax) -> None:
    """They sell the same items, so their stock and their sales would be added to the chain's."""
    ledger, items = ax_tables()["INVENTTRANS"], ax_tables()["INVENTTABLE"]
    with served.source.snapshot() as snapshot:
        since = snapshot.position.version
        before = [rows_of(snapshot, table) for table in (ledger, items)]
    for table in (ledger, items):
        columns = [column.name for column in table.columns]
        values = {"RECID": "RECID + 1000000000", "DATAAREAID": "'ua02'"}
        _administer(
            DATABASE,
            f"insert into dbo.{table.name} ({', '.join(columns)}) select"
            f" {', '.join(values.get(name, name) for name in columns)} from dbo.{table.name}",
        )
    with served.source.snapshot() as snapshot:
        assert [rows_of(snapshot, table) for table in (ledger, items)] == before
        assert snapshot.position.version > since
        assert snapshot.changes(ledger, since).read_all().num_rows == 0
    served.source.check(TABLES)
    with pytest.raises(ContractError, match=r"the company 'ua99', only of: ua01, ua02\. Set"):
        _reader(company="ua99").check(TABLES)


@pytest.mark.sqlserver
def test_the_platform_reads_ax_with_a_login_that_cannot_change_it(served: Ax) -> None:
    for statement in (
        "delete from dbo.INVENTTRANS",
        "update dbo.INVENTTRANS set QTY = 0",
        "create table dbo.MINE (RECID int)",
    ):
        with (
            pytest.raises(SourceError, match="permission"),
            _reader().connect() as connection,
        ):
            connection.cursor().execute(statement)


@pytest.mark.sqlserver
def test_a_table_that_somebody_holds_is_not_waited_for_without_end(served: Ax) -> None:
    """An index that is rebuilt offline is held to the end, and so is a change nobody commits."""
    with SqlServerAx(_admin(), COMPANY).connect() as somebody:
        somebody.cursor().execute("alter table dbo.INVENTTABLE add COLOUR int null")
        # Without a limit the reading goes on when this lets go.
        letting_go = threading.Timer(10, somebody.rollback)
        letting_go.start()
        with (
            pytest.raises(SourceError, match=r"reading AX failed: .*[Tt]imeout expired"),
            _reader(timeout_s=1).snapshot() as snapshot,
        ):
            snapshot.rows(ax_tables()["INVENTTABLE"]).read_all()
        letting_go.cancel()
        somebody.rollback()


@pytest.mark.sqlserver
def test_the_limit_is_for_an_answer_and_not_for_reading_all_of_it(served: Ax) -> None:
    """A large table is read for longer than any statement may keep us waiting."""
    table = ax_tables()["INVENTTRANS"]
    with served.source.snapshot() as snapshot:
        everything = snapshot.rows(table).read_all().num_rows
    with _reader(timeout_s=1).snapshot() as snapshot:
        begun = snapshot.rows(table)
        time.sleep(3)
        assert begun.read_all().num_rows == everything


@pytest.mark.sqlserver
def test_a_wrong_password_is_an_error_that_does_not_repeat_it(served: Ax) -> None:
    source = _reader(password="not-the-password")
    with pytest.raises(SourceError, match="cannot connect to the AX database") as caught:
        source.check(TABLES)
    assert "not-the-password" not in str(caught.value)


@pytest.mark.sqlserver
def test_a_database_restored_from_a_backup_has_another_history(served: Ax) -> None:
    """Its version passes the one that was landed before, so the version does not show it."""
    _administer("master", f"backup database {DATABASE} to disk = '{DATABASE}.bak' with init")
    served.next_night()
    with served.source.snapshot() as snapshot:
        landed = snapshot.position
    _administer(
        "master",
        f"alter database {DATABASE} set single_user with rollback immediate",
        f"restore database {DATABASE} from disk = '{DATABASE}.bak' with replace",
        f"alter database {DATABASE} set multi_user",
    )
    # Work goes on: the day that was lost is entered again, and then another one.
    assert served.stand_in is not None
    with served.world.open_journal() as journal:
        served.stand_in.advance(journal, served.world.state().night, changes_are_lost=False)
    served.next_night()
    with served.source.snapshot() as snapshot:
        assert snapshot.position.version > landed.version
        assert snapshot.position.history != landed.history


class Lost:
    """A connection whose other end is gone: neither what is asked nor closing it can work."""

    def __init__(self, *, while_reading: bool) -> None:
        self._while_reading = while_reading

    def cursor(self) -> None:
        if self._while_reading:
            raise mssql_python.OperationalError("the link is gone", "while reading")

    def close(self) -> None:
        raise mssql_python.OperationalError("the link is gone", "while closing")


def test_a_connection_that_cannot_be_closed_does_not_hide_what_went_wrong(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = SqlServerAx(SqlServerDatabase("server", 1433, "AX", "user", "secret"), COMPANY)
    monkeypatch.setattr(mssql_python, "connect", lambda *_, **__: Lost(while_reading=True))
    with (
        pytest.raises(SourceError, match=r"reading AX failed: .*while reading"),
        source.connect() as connection,
    ):
        connection.cursor()


def test_what_was_read_counts_although_the_connection_cannot_be_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = SqlServerAx(SqlServerDatabase("server", 1433, "AX", "user", "secret"), COMPANY)
    monkeypatch.setattr(mssql_python, "connect", lambda *_, **__: Lost(while_reading=False))
    with source.connect() as connection:
        connection.cursor()


@given(st.text(st.characters(exclude_categories=["Cs", "Cc"]), min_size=1, max_size=40))
def test_no_password_can_add_a_keyword_to_the_connection(password: str) -> None:
    """Braces quote a value, and a closing one inside is doubled."""
    made = SqlServerDatabase("server", 1433, "db", "user", password).connection_string
    before, _, rest = made.partition("PWD={")
    value = ""
    while True:
        part, brace, rest = rest.partition("}")
        value += part
        assert brace, "the quoted value must end"
        if not rest.startswith("}"):
            break
        value, rest = value + "}", rest[1:]
    assert value == password
    assert rest == ";Encrypt=yes;TrustServerCertificate=no"
    assert before == "Server=server,1433;Database={db};UID={user};"


def test_an_address_in_a_log_does_not_show_the_password() -> None:
    assert "correct horse" not in repr(
        SqlServerDatabase("server", 1433, "db", "user", "correct horse")
    )


def test_an_unreachable_server_is_an_error_somebody_can_act_on() -> None:
    source = SqlServerAx(SqlServerDatabase("127.0.0.1", 9, "AX", "user", "secret"), COMPANY, 5)
    with pytest.raises(SourceError, match="cannot connect to the AX database"):
        source.check(TABLES)
