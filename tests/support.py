"""What several tests need: a small chain, and a way through its nights."""

import os
import shutil
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import duckdb
import pytest

from axdemand.config import PROJECT_ROOT, Settings
from axdemand.platform import Platform
from axdemand.simulator.faults import begin_next_night
from axdemand.simulator.world import World

SEED = 7
# The tiny chain is half a year old when it goes live, so its features need less history.
HISTORY_DAYS = 56


@dataclass(frozen=True)
class Chain:
    """An invented chain and the platform that serves it, in a folder of their own."""

    platform: Platform

    @classmethod
    def at(cls, folder: Path) -> "Chain":
        settings = Settings(data_dir=folder, days_before_first_snapshot=HISTORY_DAYS)
        return cls(Platform(settings))

    def copy_to(self, folder: Path) -> "Chain":
        """The same chain at the same moment, free to go another way."""
        shutil.copytree(self.platform.settings.data_dir, folder, dirs_exist_ok=True)
        return Chain.at(folder)

    def land(self) -> None:
        """Land the present night."""
        self.platform.land_ax(self.platform.night)
        self.platform.land_carrier(self.platform.night)

    def next_night(self, fault: str | None = None) -> None:
        """Let a day pass, with a fault if one is named, and land it."""
        begin_next_night(self.platform.world, fault)
        self.land()

    def land_until(self, last: date) -> None:
        """Land every night up to and including this one."""
        if self.platform.night not in self.platform.lake.nights("ax"):
            self.land()
        while self.platform.night < last:
            self.next_night()

    def build(self) -> None:
        """Build the warehouse, with its unit tests and its checks."""
        self.platform.warehouse.dbt("build", "--quiet")

    def rows(self, query: str) -> list[tuple[Any, ...]]:
        """What a query finds in the warehouse, with the chain's truth at hand as `truth`."""
        with self.platform.warehouse.read() as connection:
            truth = str(self.platform.world.truth)
            connection.register("truth", duckdb.read_parquet(truth, connection=connection))
            return connection.execute(query).fetchall()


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
