"""What several tests need: a small chain, a way through its nights, and a way to die."""

import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from base64 import b64encode
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from hashlib import md5
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
import pytest
from bigquery_stand_in import PROJECT

from axdemand.bigquery import LEAST_PER_TABLE, BigQuery
from axdemand.cloud_lake import CloudLake
from axdemand.cloud_warehouse import CloudWarehouse
from axdemand.config import PROJECT_ROOT, Settings
from axdemand.errors import BigQueryError, BucketError, NameTaken, WarehouseError
from axdemand.platform import Platform
from axdemand.quality import Incident
from axdemand.simulator.faults import begin_next_night
from axdemand.simulator.world import World
from axdemand.warehouse import CHECK_TABLES, MAKE_TABLES, Finding, findings

SEED = 7
# The tiny chain is half a year old when it goes live, so its features need less history.
HISTORY_DAYS = 56
# On the first of these Mondays two receipts of the day before are missing. They come that week.
EARLIER_NIGHT, LAST_NIGHT = date(2026, 3, 16), date(2026, 3, 30)


@dataclass(frozen=True)
class Chain:
    """An invented chain and the platform that serves it, in a folder of their own."""

    platform: Platform

    @classmethod
    def at(cls, folder: Path, **settings: Any) -> "Chain":
        usual = {"days_before_first_snapshot": HISTORY_DAYS, "model_threads": 1}
        return cls(Platform(Settings(data_dir=folder, **{**usual, **settings})))

    def copy_to(self, folder: Path, **settings: Any) -> "Chain":
        """The same chain at the same moment, free to go another way."""
        shutil.copytree(self.platform.settings.data_dir, folder, dirs_exist_ok=True)
        return Chain.at(folder, **settings)

    def land(self) -> None:
        """Land the present night."""
        self.platform.land_ax(self.platform.night)
        self.platform.land_carrier(self.platform.night)

    def next_night(self, fault: str | None = None) -> str | None:
        """Let a day pass, land it, and return what went wrong in the chain."""
        happened = begin_next_night(self.platform.world, fault)
        self.land()
        return happened

    def land_until(self, last: date) -> None:
        """Land every night up to and including this one."""
        if self.platform.night not in self.platform.lake.nights("ax"):
            self.land()
        while self.platform.night < last:
            self.next_night()

    def build(self) -> list[Finding]:
        """Build the warehouse, record what the checks found, and return what did not pass."""
        incidents = self.platform.incidents
        self.platform.check_lake()
        incidents.begin_build()
        found, is_stopped = self._run_dbt(MAKE_TABLES)
        if not is_stopped:
            found += self._run_dbt(CHECK_TABLES)[0]
            incidents.end_build(self.platform.last_landed())
        return found

    def _run_dbt(self, command: tuple[str, ...]) -> tuple[list[Finding], bool]:
        """What did not pass, and whether any of it is critical."""
        warehouse = self.platform.warehouse
        results = warehouse.target / "run_results.json"
        results.unlink(missing_ok=True)
        try:
            warehouse.dbt(*command, "--quiet")
        except WarehouseError:
            if not results.is_file():
                raise
        outcome = json.loads(results.read_text("utf-8"))
        critical = self.platform.record_checks(self.platform.night, outcome)
        failed = [finding for finding in findings(warehouse, outcome) if not finding.passed]
        return failed, bool(critical)

    def open_incidents(self) -> dict[str, Incident]:
        return {incident.check: incident for incident in self.platform.incidents.open()}

    def rows(self, query: str) -> list[tuple[Any, ...]]:
        """What a query finds in the warehouse, with the chain's truth at hand as `truth`."""
        with self.platform.warehouse.read() as connection:
            truth = str(self.platform.world.truth)
            connection.register("truth", duckdb.read_parquet(truth, connection=connection))
            return connection.execute(query).fetchall()

    def start(self, *arguments: str) -> "subprocess.Popen[str]":
        """An `axd` command in a process of its own, which leads a group of all that it starts."""
        settings = self.platform.settings
        environment = {
            **os.environ,
            "AXD_DATA_DIR": str(settings.data_dir),
            "AXD_DAYS_BEFORE_FIRST_SNAPSHOT": str(settings.days_before_first_snapshot),
        }
        return subprocess.Popen(  # noqa: S603  # our own arguments, no shell
            [sys.executable, "-m", "axdemand.cli", *arguments],
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )


def digests(world: World) -> dict[str, Any]:
    """The rows of each table of the journal and of the truth: how many, and one number for all."""
    with world.open_journal() as connection:
        connection.register("truth", connection.read_parquet(str(world.truth)))
        names = connection.execute("select table_name from duckdb_tables()").fetchall()
        return {
            name: connection.execute(
                f"select count(*), bit_xor(hash(t)) from {name} as t"
            ).fetchall()[0]
            for (name,) in [*sorted(names), ("truth",)]
        }


class Killed(BaseException):
    """The process is gone. Not an Exception, so no handler takes it for a failed call."""


class KilledAfter:
    """A port whose n-th call still happens, and after that nothing does, in no thread."""

    def __init__(self, port: object, calls: int) -> None:
        self._port, self._left = port, calls
        self._one_at_a_time = threading.Lock()

    def __getattr__(self, name: str) -> Callable[..., Any]:
        def call(*args: Any, **kwargs: Any) -> Any:
            with self._one_at_a_time:
                if self._left == 0:
                    raise Killed
                answer = getattr(self._port, name)(*args, **kwargs)
                self._left -= 1
                if self._left == 0:
                    raise Killed
                return answer

        return call


class MemoryBucket:
    """A bucket in this process. tests/test_bucket.py holds it to the promises of a real one."""

    address = "memory://lake"

    def __init__(self, objects: dict[str, bytes] | None = None) -> None:
        self.objects = dict(objects or {})

    def create(self, name: str, file: Path) -> None:
        content = file.read_bytes()
        if self.objects.setdefault(name, content) != content:
            raise NameTaken(f"{self.address}/{name} is there and holds something else")

    def read(self, name: str) -> bytes:
        try:
            return self.objects[name]
        except KeyError:
            raise BucketError(f"{self.address}: there is no {name}") from None

    def fetch(self, name: str, to: Path) -> None:
        to.write_bytes(self.read(name))

    def listing(self, prefix: str) -> dict[str, str]:
        return {
            name: b64encode(md5(content, usedforsecurity=False).digest()).decode()
            for name, content in sorted(self.objects.items())
            if name.startswith(prefix)
        }


class MemoryBigQuery:
    """BigQuery in this process. tests/test_bigquery.py holds it to the promises of the real one."""

    def __init__(self, bucket: MemoryBucket) -> None:
        self.bucket = bucket
        self.tables: dict[str, pa.Table] = {}
        # What each run of dbt was billed.
        self.bills: dict[str, int] = {}
        self._owners: dict[str, str] = {}

    def claim(self, table: str, owner: str) -> None:
        self.tables.setdefault(table, pa.table({"data_folder": pa.array([], pa.string())}))
        if self._owners.setdefault(table, owner) != owner:
            raise WarehouseError(f"the tables beside {table} are built from another data folder")

    def load(self, table: str, schema: pa.Schema, files: Mapping[str, int], day: str) -> None:
        try:
            parts = [
                pq.read_table(pa.BufferReader(self.bucket.read(file.partition("//lake/")[2])))
                for file in files
            ]
        except (BucketError, pa.ArrowInvalid) as error:
            raise BigQueryError(f"BigQuery, {table}: {error}") from error
        found = pa.concat_tables([schema.empty_table(), *parts], promote_options="default")
        assert found.schema == schema, f"{found.schema} is not {schema}"
        assert day in schema.names
        self.tables[table] = found
        expected = sum(files.values())
        if found.num_rows != expected:
            raise BigQueryError(
                f"BigQuery, {table}: took {found.num_rows} rows instead of {expected}"
            )

    def price(self, sql: str) -> int | None:
        read = {name.replace("`", "") for name in re.findall(r"`[\w-]+`\.`\w+`\.`\w+`", sql)}
        if not read <= self.tables.keys():
            return None
        return sum(self.tables[name].nbytes + LEAST_PER_TABLE for name in read)

    def billed(self, run: str, since: datetime) -> int:
        assert since.tzinfo
        if run not in self.bills:
            raise BigQueryError(f"nothing is known of {run}")
        return self.bills[run]

    def has(self, table: str) -> bool:
        return table in self.tables

    def rows(
        self, table: str, *, only: Mapping[str, str] | None = None, limit: int | None = None
    ) -> pa.Table:
        if table not in self.tables:
            raise BigQueryError(f"Not found: Table {table}")
        found = self.tables[table]
        for name, value in (only or {}).items():
            if name in found.column_names:
                found = found.filter(pc.equal(found[name], value))
        return found.slice(0, limit)


def cloud_warehouse(chain: Chain, bigquery: BigQuery, bucket: MemoryBucket) -> CloudWarehouse:
    """The warehouse of a chain, with its tables in this BigQuery and its lake in this bucket."""
    here = chain.platform.warehouse
    return CloudWarehouse(
        here.dbt_dir,
        here.data_dir,
        here.days_before_first_snapshot,
        lake=CloudLake(chain.platform.lake.root, bucket),
        bigquery=bigquery,
        project=PROJECT,
        dataset="axdemand",
        location="us-central1",
        account="",
        max_gb=10,
    )


class InBetween:
    """A bucket before whose n-th call something else happens."""

    address = MemoryBucket.address

    def __init__(self, bucket: MemoryBucket, calls: int, happens: Callable[[], object]) -> None:
        self._bucket, self._calls, self._happens = bucket, itertools.count(1), happens
        self._at = calls
        self.has_happened = False

    def __getattr__(self, name: str) -> Callable[..., Any]:
        def call(*args: Any) -> Any:
            if next(self._calls) == self._at:
                self.has_happened = True
                self._happens()
            return getattr(self._bucket, name)(*args)

        return call


def page_version(path: Path) -> int:
    """Of the data pages in a Parquet file. No library says it, so it is read from the first."""
    first = pq.read_metadata(path).row_group(0).column(0).data_page_offset
    with path.open("rb") as file:
        file.seek(first)
        # What every page begins with: its field 1, a number, is 0 in version 1 and 3 in version 2.
        return {b"\x15\x00": 1, b"\x15\x06": 2}[file.read(2)]


def service(variable: str, what: str) -> str:
    """The address of a real service. A laptop may do without it, the pipeline may not."""
    address = os.environ.get(variable, "")
    if address:
        return address
    if os.environ.get("CI"):
        pytest.fail(f"{variable} is not set in the pipeline, so {what} was not tested")
    pytest.skip(f"set {variable} to test against {what}")


def project_file(*parts: str) -> Path:
    return PROJECT_ROOT.joinpath(*parts)
