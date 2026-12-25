"""Training recorded in MLflow, the model in use, and the forecast it makes."""

from datetime import date
from pathlib import Path
from uuid import uuid4

import mlflow
import numpy as np
import pytest
from known_answer import LAST_SNAPSHOT, as_known_on, tables_with
from support import service

from axdemand.datasets import Provenance, PublishedDataset
from axdemand.ml import registry
from axdemand.ml.design import design
from axdemand.ml.forecasting import SEED, Training, train
from axdemand.ml.registry import ModelRegistry
from axdemand.nights import landing_moment

PROVENANCE = Provenance(landing_moment(LAST_SNAPSHOT), {"code": "0.1.0+test"})


class Office:
    """A folder with published datasets and a registry of models."""

    def __init__(self, folder: Path) -> None:
        self.dataset = PublishedDataset(folder, "forecast_dataset", 1)
        self.registry = ModelRegistry("", folder / "mlflow")
        self.store = f"sqlite:///{folder / 'mlflow' / 'mlflow.db'}"

    def publish(self, uplift: float, as_of: date = LAST_SNAPSHOT) -> None:
        tables = as_known_on(tables_with(uplift), as_of)
        self.dataset.publish(as_of, tables, PROVENANCE)

    def train(self, as_of: date = LAST_SNAPSHOT, code: str = "0.1.0+test") -> Training:
        return train(self.dataset, as_of, self.registry, threads=1, code=code)


@pytest.fixture
def office(tmp_path: Path) -> Office:
    return Office(tmp_path)


def test_a_training_leaves_a_record_it_can_be_repeated_from(office: Office) -> None:
    office.publish(uplift=1.0)
    training = office.train()
    assert training.registered is not None
    run = mlflow.MlflowClient(office.store).get_run(training.registered.run_id)
    assert run.info.status == "FINISHED"
    facts = run.data.params
    assert facts["dataset_digest"] == office.dataset.manifest(LAST_SNAPSHOT).digest
    assert (facts["code"], facts["seed"]) == ("0.1.0+test", str(SEED))
    assert run.data.metrics["wape/rule and model/weeks with a promotion"] < 0.05
    assert run.data.metrics["wape/planners rule/weeks with a promotion"] > 0.35


def test_a_model_that_is_no_better_is_kept_and_not_used(office: Office) -> None:
    office.publish(uplift=0.0)
    training = office.train()
    assert training.registered is not None
    assert not training.is_used
    assert "demand-forecast/1 is not used, the rule is as good" in training.decision
    assert office.registry.champion_name() is None


@pytest.mark.mlflow
def test_a_tracking_server_keeps_the_same_records(
    office: Office, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A laptop keeps them in a file; an installation has a server with its own place for files."""
    address = service("AXD_TEST_MLFLOW", "an MLflow server")
    monkeypatch.setattr(registry, "NAME", f"demand-forecast-{uuid4().hex}")
    office.registry = ModelRegistry(address, tmp_path / "unused")
    office.publish(uplift=1.0)
    training = office.train()
    assert training.registered is not None
    champion = office.registry.champion()
    assert champion is not None
    assert (champion.version, training.is_used) == (1, True)
    rows = design(tables_with(1.0), [LAST_SNAPSHOT])
    assert np.array_equal(champion.model.forecast(rows), training.registered.model.forecast(rows))
    assert office.train(code="0.1.1+test").is_used
    assert (office.registry.champion_name() or "").endswith("/2")
    assert list((tmp_path / "unused").iterdir()) == []
