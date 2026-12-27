"""Any history of three computers with one lake: every change of AX is in it, and only once.

tests/test_cloud_lake.py goes through one trouble at a time, at each place where it can happen. Here
they come in any order. Hypothesis looks for a history that goes wrong, and prints the shortest.
"""

import itertools
import shutil
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule
from support import InBetween, Killed, KilledAfter, MemoryBucket

from axdemand.cloud_lake import CloudLake
from axdemand.contracts import Table, ax_tables
from axdemand.errors import WrongNight
from axdemand.lake import Manifest, check_lake
from axdemand.landing import land_ax
from axdemand.nights import ONE_DAY, landing_moment
from axdemand.sources.ax import Position, changes_schema

JOURNAL = ax_tables()["INVENTTRANS"]
TABLE = replace(JOURNAL, columns=tuple(c for c in JOURNAL.columns if c.name == "RECID"))

COMPUTERS = st.sampled_from(["first", "second", "third"])
CHANGES = st.integers(0, 3)
# A landing that has one night to fetch asks the bucket seven times.
CALLS = st.integers(1, 8)


class Snapshot:
    """One table. Each change has added a row, and the row has the number of the change."""

    def __init__(self, changes: int) -> None:
        self.position = Position(version=changes, history="never restored")

    def kept_since(self, table: Table) -> int:
        return 0

    def rows(self, table: Table) -> pa.RecordBatchReader:
        return pa.table([range(1, self.position.version + 1)], schema=table.schema).to_reader()

    def changes(self, table: Table, since: int) -> pa.RecordBatchReader:
        numbers = range(since + 1, self.position.version + 1)
        return pa.table([["I"] * len(numbers), numbers], schema=changes_schema(table)).to_reader()


class Ax:
    changed = 1

    def check(self, tables: list[Table]) -> None:
        """It is as the contract says."""

    @contextmanager
    def snapshot(self) -> Iterator[Snapshot]:
        yield Snapshot(self.changed)


class ThreeComputers(RuleBasedStateMachine):
    """They land into one bucket, and share nothing else."""

    def __init__(self) -> None:
        super().__init__()
        self.place = Path(mkdtemp())
        self.bucket, self.ax, self.night = MemoryBucket(), Ax(), date(2026, 3, 2)
        self.seconds = itertools.count()

    def teardown(self) -> None:
        shutil.rmtree(self.place)

    def now(self) -> datetime:
        return landing_moment(self.night) + timedelta(seconds=next(self.seconds))

    def land(self, computer: str, bucket: Any) -> None:
        # The night may be over when a landing wakes up, and then it is told so.
        with suppress(Killed, WrongNight):
            land_ax(self.ax, [TABLE], CloudLake(self.place / computer, bucket), self.night, self)

    @rule(changes=CHANGES)
    def a_night_passes(self, changes: int) -> None:
        self.night += ONE_DAY
        self.ax.changed += changes

    @rule(computer=COMPUTERS)
    def one_lands(self, computer: str) -> None:
        self.land(computer, self.bucket)

    @rule(computer=COMPUTERS, calls=CALLS)
    def one_dies(self, computer: str, calls: int) -> None:
        self.land(computer, KilledAfter(self.bucket, calls))

    @rule(computer=COMPUTERS, calls=CALLS, other=COMPUTERS, changes=CHANGES, it_dawns=st.booleans())
    def one_sleeps(
        self, computer: str, calls: int, other: str, changes: int, it_dawns: bool
    ) -> None:
        def meanwhile() -> None:
            self.ax.changed += changes
            if it_dawns:
                self.night += ONE_DAY
            if other != computer:  # its own lock is not free
                self.land(other, self.bucket)

        self.land(computer, InBetween(self.bucket, calls, meanwhile))

    @rule(computer=COMPUTERS)
    def one_loses_its_disk(self, computer: str) -> None:
        shutil.rmtree(self.place / computer, ignore_errors=True)

    @invariant()
    def every_change_is_there_once(self) -> None:
        log = self.bucket.listing("ax/log/")
        landed = [Manifest.model_validate_json(self.bucket.read(entry)) for entry in log]
        found: list[int] = []
        for manifest in landed:
            table = manifest.tables[TABLE.name]
            name = f"ax/night={manifest.night}/{TABLE.name}-{table.sha256[:16]}.parquet"
            found += pq.read_table(pa.BufferReader(self.bucket.read(name)))["RECID"].to_pylist()
        last = landed[-1].position if landed else None
        assert found == list(range(1, last.version + 1 if last else 1))
        nights = [manifest.night for manifest in landed]
        assert nights == sorted(set(nights))

    @rule(computer=COMPUTERS)
    def one_can_be_built_from(self, computer: str) -> None:
        lake = CloudLake(self.place / computer, self.bucket)
        with lake.lock("ax"):
            lake.refresh("ax")
        assert check_lake(lake, "ax") == len(self.bucket.listing("ax/log/"))


TestThreeComputers = ThreeComputers.TestCase
TestThreeComputers.settings = settings(max_examples=40, stateful_step_count=20)
