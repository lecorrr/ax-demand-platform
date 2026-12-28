"""Chains the tests share. Building one takes seconds, so each is built once for all workers."""

import fcntl
import json
import os
import shutil
import time
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from hypothesis import settings
from support import (
    EARLIER_NIGHT,
    LAST_NIGHT,
    SEED,
    Chain,
    MemoryBigQuery,
    MemoryBucket,
    cloud_warehouse,
    service,
)

from axdemand.bucket import GoogleBucket
from axdemand.ml.registry import MLFLOW_SETTINGS
from axdemand.simulator.world import World, build_world

# Before any test imports MLflow itself, or it would report the tests to its makers.
os.environ.update(MLFLOW_SETTINGS)
# Whoever runs the tests may have a lake and a warehouse of their own in .env, and no test may ever
# touch them. The environment wins over the file, in this process and in those it starts.
os.environ.update(AXD_LAKE="", AXD_LAKE_ACCOUNT="", AXD_WAREHOUSE="duckdb")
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
    """The same chain as it was built two weeks before its last night. Not to be changed."""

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


@pytest.fixture(scope="session")
def described(built: Chain, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """What dbt says of the project when it is for BigQuery. Nobody has to be signed in for it."""

    def make(folder: Path) -> None:
        warehouse = cloud_warehouse(built, MemoryBigQuery(MemoryBucket()), MemoryBucket())
        manifest = replace(warehouse, data_dir=folder).manifest
        (folder / "manifest.json").write_text(json.dumps(manifest), "utf-8")

    path = _once(tmp_path_factory, "described", make) / "manifest.json"
    manifest: dict[str, Any] = json.loads(path.read_bytes())
    return manifest


@pytest.fixture
def storage_stand_in(monkeypatch: pytest.MonkeyPatch) -> Iterator[GoogleBucket]:
    """An empty path in the stand-in for Cloud Storage, reached as Google's library reaches it.

    It keeps everything in its memory, so a test takes back what it has put there.
    """
    address = service("AXD_TEST_STORAGE", "Cloud Storage")
    from google.api_core.exceptions import Conflict
    from google.cloud import storage

    monkeypatch.setenv("STORAGE_EMULATOR_HOST", address)
    client = storage.Client(project="axd-local")
    with suppress(Conflict):
        client.create_bucket("axd-lake")
    path = uuid4().hex
    yield GoogleBucket(f"gs://axd-lake/{path}")
    for blob in client.list_blobs("axd-lake", prefix=path):
        blob.delete()
