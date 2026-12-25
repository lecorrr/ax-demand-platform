"""Chains the tests share. Building one takes seconds, so each is built once for all workers."""

import fcntl
import os
import shutil
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from support import SEED, Chain

from axdemand.simulator.world import World, build_world

# Half a day from Kyiv and from UTC: a moment that has lost its zone lands on another date.
os.environ["TZ"] = "Pacific/Auckland"
time.tzset()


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
