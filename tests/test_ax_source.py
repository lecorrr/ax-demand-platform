"""What a landing relies on when it reads AX, tried on the replay of the invented chain."""

import shutil
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from axdemand.contracts import Table, ax_tables
from axdemand.simulator.faults import begin_next_night
from axdemand.simulator.replay import ReplayAx
from axdemand.simulator.world import SimulatedClock, World
from axdemand.sources.ax import AxSnapshot, AxSource

TABLES = list(ax_tables().values())
TRACKED = [table for table in TABLES if table.load == "changes"]
# In this chain AX deletes rows on the 23rd: web orders that were cancelled.
BEFORE_DELETIONS = date(2026, 3, 21)


@dataclass
class Ax:
    """A source of AX, and a way to let its next night happen."""

    source: AxSource
    world: World

    def next_night(self, fault: str | None = None) -> date:
        begin_next_night(self.world, fault)
        return self.world.state().night


@pytest.fixture
def ax(tiny_world: World, tmp_path: Path) -> Ax:
    shutil.copytree(tiny_world.folder, tmp_path / "sim")
    world = World(tmp_path / "sim")
    return Ax(ReplayAx(world, SimulatedClock(world)), world)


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
    for _ in range(3):
        ax.next_night()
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
