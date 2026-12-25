"""Chains the tests share. Building one takes seconds, so each is built once for all workers."""

import fcntl
import os
import shutil
import time
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path

import pytest
from hypothesis import settings
from support import SEED, Chain

from axdemand.ml.registry import MLFLOW_SETTINGS
from axdemand.simulator.world import World, build_world

LAST_NIGHT = date(2026, 3, 30)
# On this Monday a receipt of the week before is still missing. It comes on Wednesday.
EARLIER_NIGHT = date(2026, 3, 23)

# Before any test imports MLflow itself, or it would report the tests to its makers.
os.environ.update(MLFLOW_SETTINGS)
# Half a day from Kyiv and from UTC: a moment that has lost its zone lands on another date.
os.environ["TZ"] = "Pacific/Auckland"
time.tzset()
# A machine that is busy is no reason to fail.
settings.register_profile("patient", deadline=None)
settings.load_profile("patient")


@pytest.fixture(autouse=True)
def same_environment() -> Iterator[None]:
    """Dagster hands dbt its variables through this process, and they end with the test."""
    before = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(before)


def _once(factory: pytest.TempPathFactory, name: str, make: Callable[[Path], object]) -> Path:
    """A folder that the first worker to ask for it fills, and the others wait for."""
    base = factory.getbasetemp()
    # Under pytest-xdist every worker has its own folder inside the one they share.
    shared = base.parent if base.name.startswith("popen-") else base
    folder = shared / name
    with (shared / f"{name}.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not folder.exists():
            unfinished = shared / f"{name}.unfinished"
            shutil.rmtree(unfinished, ignore_errors=True)
            make(unfinished)
            unfinished.rename(folder)
    return folder


@pytest.fixture(scope="session")
def tiny_world(tmp_path_factory: pytest.TempPathFactory) -> World:
    """Three stores and eighteen items on the night of their first landing. Not to be changed."""
    return World(_once(tmp_path_factory, "world", lambda folder: build_world(folder, "tiny", SEED)))


@pytest.fixture
def chain(tiny_world: World, tmp_path: Path) -> Chain:
    """A chain of one's own on the night of its first landing, with nothing landed yet."""
    return _started(tiny_world, tmp_path / "data")


def _started(world: World, folder: Path) -> Chain:
    shutil.copytree(world.folder, folder / "sim")
    return Chain.at(folder)


@pytest.fixture(scope="session")
def built(tiny_world: World, tmp_path_factory: pytest.TempPathFactory) -> Chain:
    """The tiny chain after its last night, landed and built. Not to be changed."""

    def make(folder: Path) -> None:
        chain = _started(tiny_world, folder)
        chain.land_until(LAST_NIGHT)
        chain.build()

    return Chain.at(_once(tmp_path_factory, "built", make))


@pytest.fixture(scope="session")
def built_earlier(built: Chain, tmp_path_factory: pytest.TempPathFactory) -> Chain:
    """The same chain as it was built a week before its last night. Not to be changed."""

    def make(folder: Path) -> None:
        chain = built.copy_to(folder)
        lake, world = chain.platform.lake, chain.platform.world
        for source in ("ax", "carrier"):
            for night in lake.nights(source):
                if night > EARLIER_NIGHT:
                    shutil.rmtree(lake.folder(source, night))
        world.save_state(world.state().model_copy(update={"night": EARLIER_NIGHT}))
        chain.platform.warehouse.database.unlink()
        chain.build()

    return Chain.at(_once(tmp_path_factory, "built_earlier", make))
