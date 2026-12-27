"""Processes that are killed in the middle, and processes that work at the same time."""

import gc
import itertools
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any

import mlflow
import pyarrow.parquet as pq
import pytest
from known_answer import LAST_SNAPSHOT, tables_with
from support import Chain, Killed, KilledAfter, digests

from axdemand.contracts import Table, ax_tables
from axdemand.errors import DatasetError, SourceError
from axdemand.lake import Lake
from axdemand.landing import land_ax
from axdemand.ml import registry
from axdemand.ml.backtest import backtest_dates, rows_known_on, run_backtest
from axdemand.ml.model import PromotionModel
from axdemand.ml.registry import ModelRegistry
from axdemand.orchestration import run_job
from axdemand.simulator.faults import begin_next_night
from axdemand.simulator.sqlserver import AxStandIn
from axdemand.sources.ax import AxSource

FIRST_NIGHT, SECOND_NIGHT = date(2026, 3, 2), date(2026, 3, 3)
FEWEST_CALLS = 5


# Killed ----------------------------------------------------------------------------------------


def test_a_night_killed_while_it_builds_publishes_nothing_and_the_next_run_finishes_it(
    built: Chain, tmp_path: Path
) -> None:
    """Some tables are of tonight, the others of the night before, and no check has seen them."""
    chain = built.copy_to(tmp_path / "data")
    platform = chain.platform
    built_on = platform.incidents.built_on
    assert built_on == platform.night
    run = chain.start("night", "--job", "nightly")
    log = platform.warehouse.target / "build" / "dbt.log"
    _wait_until_dbt_has_made(log, "int_sale_versions", run)
    os.killpg(run.pid, signal.SIGKILL)
    run.communicate()

    assert platform.incidents.built_on is None
    with pytest.raises(DatasetError, match="was not built to its end: run `axd night` again"):
        platform.publish_dataset()
    assert run_job(platform, "nightly").failures == ()
    assert platform.incidents.built_on == built_on
    platform.publish_dataset()
    assert set(chain.open_incidents()) == set(built.open_incidents())


def _wait_until_dbt_has_made(log: Path, table: str, run: "subprocess.Popen[str]") -> None:
    made = f'"sql table model main.{table}", "execution_time"'
    give_up_at = time.monotonic() + 120
    while not (log.is_file() and made in log.read_text(encoding="utf-8")):
        assert run.poll() is None, "the night was over before it was killed"
        assert time.monotonic() < give_up_at, f"{table} was not made"
        time.sleep(0.02)


class DyingReader:
    """An AX whose reader is killed after so many reads."""

    def __init__(self, ax: AxSource, calls: int) -> None:
        self._ax, self._calls = ax, calls

    def check(self, tables: list[Table]) -> None:
        self._ax.check(tables)

    @contextmanager
    def snapshot(self) -> Iterator[Any]:
        with self._ax.snapshot() as snapshot:
            dying: Any = KilledAfter(snapshot, self._calls)
            dying.position = snapshot.position
            yield dying


def test_a_landing_killed_anywhere_is_not_there_and_the_next_one_is_whole(
    chain: Chain, monkeypatch: pytest.MonkeyPatch
) -> None:
    chain.land()
    begin_next_night(chain.platform.world)
    platform, tables = chain.platform, list(ax_tables().values())
    platform.land_ax(SECOND_NIGHT)
    whole = _landed(platform.lake, SECOND_NIGHT)
    for calls in itertools.count(1):
        shutil.rmtree(platform.lake.folder("ax", SECOND_NIGHT))
        was_killed = False
        with monkeypatch.context() as patch:
            # A process that is killed clears nothing away.
            patch.setattr("axdemand.folders.shutil.rmtree", lambda *_, **__: None)
            try:
                reader = DyingReader(platform.ax, calls)
                land_ax(reader, tables, platform.lake, SECOND_NIGHT, platform.clock)
            except Killed:
                was_killed = True
                assert platform.lake.nights("ax") == [FIRST_NIGHT]
        platform.land_ax(SECOND_NIGHT)
        assert _landed(platform.lake, SECOND_NIGHT) == whole, calls
        if not was_killed:
            break  # every read has been the last one
    assert calls > len(tables)


def _landed(lake: Lake, night: date) -> tuple[Any, ...]:
    """How far a night was read, and its rows. AX gives them in no particular order."""
    manifest = lake.manifest("ax", night)
    rows = {
        name: sorted(map(str, pq.read_table(lake.folder("ax", night) / table.file).to_pylist()))
        for name, table in manifest.tables.items()
    }
    return manifest.position, manifest.read_at, rows


class ServerWithAMemory(AxStandIn):
    """A SQL Server that knows how far it is, like the real one, and has nothing else."""

    def __init__(self) -> None:
        self.nights: list[date] = []

    def advance(self, journal: Any, night: date, *, changes_are_lost: bool) -> None:
        if night not in self.nights:
            self.nights.append(night)


def test_a_day_of_the_chain_killed_anywhere_passes_once(chain: Chain, tmp_path: Path) -> None:
    """It begins in three places. A second try must not add the trouble to the journal again."""
    whole = chain.copy_to(tmp_path / "whole").platform.world
    happened = begin_next_night(whole, "double-posting", ServerWithAMemory())
    for calls in itertools.count(1):
        world = chain.copy_to(tmp_path / str(calls)).platform.world
        server = ServerWithAMemory()
        dying: Any = KilledAfter(world, calls)
        was_killed = False
        try:
            begin_next_night(dying, "double-posting", server)
        except Killed:
            was_killed = True
        gc.collect()  # the files a dead process had open are closed
        if world.state().night == FIRST_NIGHT:
            assert begin_next_night(world, "double-posting", server) == happened
        assert (world.state(), digests(world)) == (whole.state(), digests(whole)), calls
        assert server.nights == [SECOND_NIGHT]
        if not was_killed:
            break  # every call has been the last one
    assert calls > FEWEST_CALLS


def test_a_day_that_sql_server_did_not_take_goes_on_with_the_trouble_it_began_with(
    chain: Chain, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: Any, **__: Any) -> None:
        raise SourceError("no room left")

    world, server = chain.platform.world, ServerWithAMemory()
    with monkeypatch.context() as patch:
        patch.setattr(ServerWithAMemory, "advance", refuse)
        with pytest.raises(SourceError, match="no room left"):
            begin_next_night(world, "late-correction", server)
    assert world.state().night == FIRST_NIGHT
    begun = digests(world)
    happened = begin_next_night(world, None, server)
    assert happened is not None
    assert "is written off as of" in happened
    assert (server.nights, digests(world)) == ([SECOND_NIGHT], begun)


def test_a_training_killed_anywhere_is_one_run_and_one_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next training completes what is there, and the model is in use."""
    tables = tables_with(1.0)
    model = PromotionModel.train(rows_known_on(tables, LAST_SNAPSHOT), seed=1, threads=1)
    backtest = run_backtest(tables, backtest_dates(tables), seed=1, threads=1)
    facts = {"dataset": "a", "code": "b"}
    connect = mlflow.MlflowClient

    def keep() -> None:
        models = ModelRegistry("", tmp_path)
        models.follow_backtest(models.register("a run", facts, backtest, model).version)

    for calls in itertools.count(1):
        # Under a new name nothing is there yet, neither the experiment nor the model.
        monkeypatch.setattr(registry, "NAME", f"demand-forecast-{calls}")
        was_killed = False
        with monkeypatch.context() as patch:
            patch.setattr(
                mlflow, "MlflowClient", lambda n=calls, **where: KilledAfter(connect(**where), n)
            )
            try:
                keep()
            except Killed:
                was_killed = True
        keep()
        client = connect(f"sqlite:///{tmp_path / 'mlflow.db'}")
        (run,) = client.search_runs([_experiment(client)])
        (version,) = client.search_model_versions(f"name = '{registry.NAME}'")
        in_use = client.get_model_version_by_alias(registry.NAME, registry.CHAMPION)
        assert (run.info.status, run.data.params) == ("FINISHED", facts), calls
        assert version.run_id == in_use.run_id == run.info.run_id, calls
        if not was_killed:
            break
    assert calls > FEWEST_CALLS


OPEN_A_STORE = """
import sys
from pathlib import Path
from axdemand.ml.registry import ModelRegistry
print(ModelRegistry("", Path(sys.argv[1])).champion_name())
"""


def _open_a_store(folder: Path) -> "subprocess.Popen[str]":
    return subprocess.Popen(  # noqa: S603  # our own arguments, no shell
        [sys.executable, "-c", OPEN_A_STORE, str(folder)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True,
    )  # fmt: skip


def test_a_store_of_models_is_not_seen_before_it_is_whole(tmp_path: Path) -> None:
    """MLflow makes its tables one by one, and never goes on with a file that has some of them."""
    with _open_a_store(tmp_path) as process:
        while not any(file.stat().st_size for file in tmp_path.rglob("*.db")):
            assert process.poll() is None, "the store was made before anybody could look"
            time.sleep(0.001)
        os.killpg(process.pid, signal.SIGKILL)
    assert not (tmp_path / "mlflow.db").exists()
    assert ModelRegistry("", tmp_path).champion_name() is None
    assert sorted(path.name for path in tmp_path.rglob("*")) == [".lock", ".making", "mlflow.db"]


def test_processes_that_meet_at_a_new_store_of_models_make_it_once(tmp_path: Path) -> None:
    processes = [_open_a_store(tmp_path) for _ in range(4)]
    said = [process.communicate(timeout=120)[0] for process in processes]
    assert said == ["None\n"] * 4


def _experiment(client: mlflow.MlflowClient) -> str:
    found = client.get_experiment_by_name(registry.NAME)
    assert found is not None
    return str(found.experiment_id)


# At the same time ------------------------------------------------------------------------------


def test_two_nights_started_at_once_end_like_one(chain: Chain) -> None:
    """Somebody runs a night by hand while the schedule starts it, on a machine that is new."""
    runs = [chain.start("night", "--job", "nightly") for _ in range(2)]
    said = [run.communicate(timeout=300)[0] for run in runs]
    assert [run.returncode for run in runs] == [0, 0], "\n".join(said)
    assert chain.platform.lake.nights("ax") == [FIRST_NIGHT]
    assert chain.platform.incidents.built_on == FIRST_NIGHT
    assert chain.open_incidents() == {}


OPEN_DAGSTERS_RECORDS = """
import sys, time
from pathlib import Path
import dagster as dg
from axdemand.config import load_settings
from axdemand.orchestration import prepare_home
from axdemand.platform import Platform
platform, begin = Platform(load_settings()), Path(sys.argv[1])
print("ready", flush=True)
while not begin.exists():
    time.sleep(0.001)
prepare_home(platform)
with dg.DagsterInstance.get() as instance:
    print("runs:", instance.get_runs_count())
"""


def test_dagsters_records_are_made_once_however_many_open_them(tmp_path: Path) -> None:
    """On a new machine the first makes the tables, and Dagster does not expect a second."""
    begin = tmp_path / "begin"
    environment = {**os.environ, "AXD_DATA_DIR": str(tmp_path / "data")}
    command = [sys.executable, "-c", OPEN_DAGSTERS_RECORDS, str(begin)]
    runs = [
        subprocess.Popen(  # noqa: S603  # our own arguments, no shell
            command, env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
        )
        for _ in range(4)
    ]
    for run in runs:
        assert run.stdout is not None
        assert run.stdout.readline() == "ready\n"
    begin.touch()
    said = [run.communicate(timeout=60)[0] for run in runs]
    assert said == ["runs: 0\n"] * 4


def test_a_landing_waits_for_the_build_and_the_warehouse_is_of_one_night(chain: Chain) -> None:
    """Every model reads the lake at its own moment, and so do some checks."""
    platform = chain.platform
    run = chain.start("night", "--job", "nightly")
    log = platform.warehouse.target / "build" / "dbt.log"
    _wait_until_dbt_has_made(log, "stg_ax__items", run)
    chain.next_night()
    built_on = platform.incidents.built_on
    said = run.communicate(timeout=300)[0]
    versions = chain.rows(
        "select table_name from duckdb_columns()"
        " where schema_name = 'main' and column_name = 'known_from' order by 1"
    )
    newest = {
        table: chain.rows(f"select max(known_from) from {table}")[0][0] for (table,) in versions
    }
    assert {table: known for table, known in newest.items() if known > FIRST_NIGHT} == {}, said
    assert (run.returncode, built_on) == (0, FIRST_NIGHT)
    for source in ("ax", "carrier"):
        assert platform.lake.nights(source) == [FIRST_NIGHT, SECOND_NIGHT]


READ_FOR_A_WHILE = """
import sys, time, duckdb
with duckdb.connect(sys.argv[1], read_only=True) as connection:
    print("reading", flush=True)
    time.sleep(3)
"""


def test_a_build_waits_for_somebody_who_reads(built: Chain, tmp_path: Path) -> None:
    """DuckDB lets nobody write meanwhile, and a night must not fail because of `axd explain`."""
    warehouse = built.copy_to(tmp_path / "data").platform.warehouse
    command = [sys.executable, "-c", READ_FOR_A_WHILE, str(warehouse.database)]
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as reader:  # noqa: S603
        assert reader.stdout is not None
        assert reader.stdout.readline() == "reading\n"
        warehouse.dbt("run", "--select", "calendar_weeks")
        assert reader.wait(timeout=30) == 0
