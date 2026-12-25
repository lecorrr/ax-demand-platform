"""What several tests need: a small chain, and a way through its nights."""

import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from axdemand.config import PROJECT_ROOT, Settings
from axdemand.platform import Platform
from axdemand.simulator.faults import begin_next_night
from axdemand.simulator.world import World

SEED = 7


@dataclass(frozen=True)
class Chain:
    """An invented chain and the platform that serves it, in a folder of their own."""

    platform: Platform

    @classmethod
    def at(cls, folder: Path) -> "Chain":
        return cls(Platform(Settings(data_dir=folder)))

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
