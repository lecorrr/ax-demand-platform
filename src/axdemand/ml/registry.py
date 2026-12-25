"""MLflow: the record of every training run, and which model is in use."""

import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import SQLAlchemyError

from axdemand.errors import ForecastError
from axdemand.folders import flush, folder_lock, sha256_of
from axdemand.ml.backtest import Backtest
from axdemand.ml.model import PromotionModel

if TYPE_CHECKING:
    from mlflow import MlflowClient
    from mlflow.entities import Metric, Run
    from mlflow.entities.model_registry import ModelVersion

# MLflow reads these when it is imported. It would otherwise report its use to its makers, retry a
# server that is down for many minutes, and talk among our own output.
MLFLOW_SETTINGS = {
    "MLFLOW_DISABLE_TELEMETRY": "true",
    "MLFLOW_HTTP_REQUEST_TIMEOUT": "30",
    "MLFLOW_HTTP_REQUEST_MAX_RETRIES": "3",
    "MLFLOW_ENABLE_ARTIFACTS_PROGRESS_BAR": "false",
    "MLFLOW_DISABLE_AGENT_HINT": "1",
}

# Making a new store takes seconds, and longer on a busy machine.
STORE_TIMEOUT_S = 120

NAME = "demand-forecast"
CHAMPION = "champion"
# On the registered model while a person's choice stands: who made it.
CHOSEN_BY = "chosen_by"
# On every run: a digest of what it was made from and what came out, by which it is found again.
IDENTITY = "identity"


@cache
def _mlflow() -> Any:
    """MLflow, imported when it is first needed: that takes seconds."""
    for name, value in MLFLOW_SETTINGS.items():
        os.environ.setdefault(name, value)
    import mlflow

    for name in ("mlflow", "alembic"):
        logging.getLogger(name).setLevel(logging.WARNING)
    return mlflow


@contextmanager
def _errors_as_ours() -> Iterator[None]:
    try:
        yield
    except _mlflow().exceptions.MlflowException as error:
        raise ForecastError(f"MLflow: {error}") from error
    except SQLAlchemyError as error:
        # A trouble with the file of the runs comes through as it is, with a statement after it.
        raise ForecastError(f"MLflow: {str(error).splitlines()[0]}") from error


def _address(store: Path) -> str:
    return f"sqlite:///{store.resolve()}"


def _connect(address: str) -> "MlflowClient":
    client: MlflowClient = _mlflow().MlflowClient(tracking_uri=address, registry_uri=address)
    return client


def _plain(name: str) -> str:
    """The name without what MLflow does not allow in the name of a metric."""
    return re.sub(r"[^\w\-. :/]", "", name)


def _identity(facts: dict[str, str], folder: Path) -> str:
    files = {path.name: sha256_of(path) for path in folder.iterdir()}
    return hashlib.sha256(json.dumps([facts, files], sort_keys=True).encode()).hexdigest()


def _metrics(backtest: Backtest) -> "list[Metric]":
    now_ms = int(time.time() * 1000)
    return [
        _mlflow().entities.Metric(
            f"{measure}/{_plain(score.method)}/{_plain(score.slice)}", value, now_ms, 0
        )
        for score in backtest.scores
        for measure, value in (("wape", score.wape), ("bias", score.bias))
    ]


@dataclass(frozen=True)
class RegisteredModel:
    """A model with the version it is registered under."""

    version: int
    run_id: str
    model: PromotionModel

    @property
    def name(self) -> str:
        return f"{NAME}/{self.version}"


class ModelRegistry:
    """The runs and models on a tracking server, or in a SQLite file in the data folder."""

    def __init__(self, tracking_uri: str, folder: Path) -> None:
        self._folder = folder
        self._is_local = not tracking_uri
        self._store = folder / "mlflow.db"
        self._uri = tracking_uri or _address(self._store)
        self._opened: MlflowClient | None = None

    @property
    def _client(self) -> "MlflowClient":
        if self._opened is None:
            if self._is_local and not self._store.exists():
                self._make_store()
            self._opened = _connect(self._uri)
        return self._opened

    def _make_store(self) -> None:
        """Make the file of the runs, which nobody sees before all of its tables are there.

        MLflow makes them one by one. It can go on neither with a file that has some of them, nor
        while somebody else makes the rest.
        """
        # Whoever trains holds the lock of the folder above, so this one has its own.
        making = self._folder / ".making"
        with folder_lock(making, wait_s=STORE_TIMEOUT_S):
            if self._store.exists():
                return
            for left in making.glob("tmp*"):  # by processes that were killed
                shutil.rmtree(left)
            # A new name each time: MLflow remembers in this process where it has made tables.
            with tempfile.TemporaryDirectory(dir=making, prefix="tmp") as folder:
                made = Path(folder, self._store.name)
                _connect(_address(made)).search_experiments(max_results=1)
                flush(made)
                made.rename(self._store)
            flush(self._folder)

    @_errors_as_ours()
    def register(
        self, name: str, facts: dict[str, str], backtest: Backtest, model: PromotionModel
    ) -> RegisteredModel:
        """Keep a training as a run, and its model as the next version.

        A run is called finished last. What a killed process has left of one is found and completed,
        and a training that is only repeated changes nothing.
        """
        with tempfile.TemporaryDirectory() as folder:
            model.save(Path(folder))
            run = self._run_of(name, _identity(facts, Path(folder)))
            run_id = str(run.info.run_id)
            if run.info.status != "FINISHED":
                params = [_mlflow().entities.Param(key, value) for key, value in facts.items()]
                self._client.log_batch(run_id, _metrics(backtest), params)
                self._client.log_artifacts(run_id, folder, "model")
                self._create_if_missing()
                if self._version_of(run_id) is None:
                    self._client.create_model_version(NAME, f"runs:/{run_id}/model", run_id)
                self._client.set_terminated(run_id)
        version = self._version_of(run_id)
        if version is None:
            raise ForecastError(f"the model of run {run_id} was deleted from the registry")
        return RegisteredModel(version, run_id, model)

    def _run_of(self, name: str, identity: str) -> "Run":
        experiment = self._experiment()
        found = self._client.search_runs([experiment], f"tags.{IDENTITY} = '{identity}'")
        if found:
            return found[0]
        return self._client.create_run(experiment, run_name=name, tags={IDENTITY: identity})

    def _version_of(self, run_id: str) -> int | None:
        found = self._client.search_model_versions(f"run_id = '{run_id}'")
        return int(found[0].version) if found else None

    def _create_if_missing(self) -> None:
        try:
            self._client.create_registered_model(NAME)
        except _mlflow().exceptions.MlflowException as error:
            if error.error_code != "RESOURCE_ALREADY_EXISTS":
                raise

    @_errors_as_ours()
    def follow_backtest(self, version: int | None) -> None:
        """Forecast with this version from now on, unless a person has chosen another."""
        if self.chosen_by() is None:
            self._use(version)

    @_errors_as_ours()
    def choose(self, version: int | None, who: str) -> None:
        """A person's choice, which stands whatever later backtests say."""
        self._use(version)
        self._create_if_missing()
        self._client.set_registered_model_tag(NAME, CHOSEN_BY, who)

    @_errors_as_ours()
    def ask_backtest_again(self) -> None:
        """End a person's choice: the next training decides."""
        if self.chosen_by() is not None:
            self._client.delete_registered_model_tag(NAME, CHOSEN_BY)

    @_errors_as_ours()
    def chosen_by(self) -> str | None:
        """Who chose what forecasts are made with, or None when a backtest did."""
        try:
            who: str | None = self._client.get_registered_model(NAME).tags.get(CHOSEN_BY)
        except _mlflow().exceptions.MlflowException as error:
            if error.error_code == "RESOURCE_DOES_NOT_EXIST":
                return None  # no model yet
            raise
        return who

    def _use(self, version: int | None) -> None:
        """Make a version the one forecasts are made with; None is the planner's rule alone."""
        if version is None:
            if self._champion_version() is not None:
                self._client.delete_registered_model_alias(NAME, CHAMPION)
            return
        try:
            self._client.get_model_version(NAME, str(version))
        except _mlflow().exceptions.MlflowException as error:
            if error.error_code != "RESOURCE_DOES_NOT_EXIST":
                raise
            raise ForecastError(f"there is no version {version} of {NAME}") from error
        self._client.set_registered_model_alias(NAME, CHAMPION, str(version))

    @_errors_as_ours()
    def champion_name(self) -> str | None:
        """The name of the model in use, or None when forecasts are the planner's rule alone."""
        found = self._champion_version()
        return None if found is None else f"{NAME}/{found.version}"

    @_errors_as_ours()
    def champion(self) -> RegisteredModel | None:
        """The model in use, or None when forecasts are the planner's rule alone."""
        found = self._champion_version()
        if found is None:
            return None
        with tempfile.TemporaryDirectory() as folder:
            path = self._client.download_artifacts(str(found.run_id), "model", folder)
            model = PromotionModel.load(Path(path))
        return RegisteredModel(int(found.version), str(found.run_id), model)

    def _champion_version(self) -> "ModelVersion | None":
        try:
            return self._client.get_model_version_by_alias(NAME, CHAMPION)
        except _mlflow().exceptions.MlflowException as error:
            if error.error_code in {"RESOURCE_DOES_NOT_EXIST", "INVALID_PARAMETER_VALUE"}:
                return None  # no model yet, or none in use
            raise

    def _experiment(self) -> str:
        found = self._client.get_experiment_by_name(NAME)
        if found is not None:
            return str(found.experiment_id)
        # A tracking server has its own place for files; the local store is told one.
        place = (self._folder / "artifacts").resolve().as_uri() if self._is_local else None
        return str(self._client.create_experiment(NAME, artifact_location=place))
