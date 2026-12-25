"""Training recorded in MLflow, the model in use, and the forecast it makes."""

from datetime import date
from pathlib import Path
from uuid import uuid4

import mlflow
import numpy as np
import pytest
from known_answer import LAST_SNAPSHOT, as_known_on, tables_with
from support import Chain, service

from axdemand.datasets import Provenance, PublishedDataset
from axdemand.errors import ForecastError
from axdemand.ml import registry
from axdemand.ml.design import design
from axdemand.ml.forecasting import SEED, Training, publish_forecast, train
from axdemand.ml.registry import ModelRegistry
from axdemand.nights import landing_moment

PROVENANCE = Provenance(landing_moment(LAST_SNAPSHOT), {"code": "0.1.0+test"})


class Office:
    """A folder with published datasets, forecasts and a registry of models."""

    def __init__(self, folder: Path) -> None:
        self.dataset = PublishedDataset(folder, "forecast_dataset", 1)
        self.forecasts = PublishedDataset(folder, "demand_forecast", 1)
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


def test_a_model_that_earns_its_place_makes_the_forecast(office: Office) -> None:
    office.publish(uplift=1.0)
    training = office.train()
    assert training.is_used
    assert training.decision.startswith("demand-forecast/1 is in use: error in promotion weeks 0.0")
    champion = office.registry.champion()
    assert champion is not None
    manifest = publish_forecast(
        office.dataset, office.forecasts, LAST_SNAPSHOT, champion, PROVENANCE
    )
    assert manifest.made_from["model"] == "demand-forecast/1"
    assert manifest.made_from["dataset_digest"] == office.dataset.manifest(LAST_SNAPSHOT).digest
    forecast = office.forecasts.read(LAST_SNAPSHOT, "demand_forecast")
    assert forecast.num_rows == 60 * 52
    rows = design(tables_with(1.0), [LAST_SNAPSHOT])
    corrected = forecast["corrected_by_model"].to_numpy(zero_copy_only=False)
    assert np.array_equal(corrected, rows.is_promoted)
    units = forecast["demand_units"].to_numpy()
    assert np.array_equal(units, champion.model.forecast(rows)), "as in training, after loading"


def test_the_very_first_training_of_a_platform_is_recorded(chain: Chain) -> None:
    """It holds the folder of the models while the registry makes its file in there."""
    platform = chain.platform
    platform.dataset.publish(LAST_SNAPSHOT, tables_with(1.0), PROVENANCE)
    training = platform.train()
    assert isinstance(training, Training), training
    assert platform.registry.champion_name() == "demand-forecast/1"
    assert chain.open_incidents() == {}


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


def test_the_rule_makes_the_forecast_when_no_model_is_better(office: Office) -> None:
    """Whatever was in use before: a model is for the dataset it was judged on."""
    office.publish(uplift=1.0)
    assert office.train().is_used
    early = date(2025, 3, 3)
    office.publish(uplift=1.0, as_of=early)
    training = office.train(early)
    assert (training.registered, training.is_used) == (None, False)
    assert training.decision.startswith("no model was trained: ")
    assert office.registry.champion() is None
    manifest = publish_forecast(office.dataset, office.forecasts, early, None, PROVENANCE)
    assert manifest.made_from["model"] == "planner's rule alone"
    forecast = office.forecasts.read(early, "demand_forecast")
    assert not any(forecast["corrected_by_model"].to_pylist())
    rule = design(tables_with(1.0), [early]).rule_units
    assert np.array_equal(forecast["demand_units"].to_numpy(), rule)


def test_a_model_that_is_no_better_is_kept_and_not_used(office: Office) -> None:
    office.publish(uplift=0.0)
    training = office.train()
    assert training.registered is not None
    assert not training.is_used
    assert "demand-forecast/1 is not used, the rule is as good" in training.decision
    assert office.registry.champion_name() is None


def test_going_back_to_an_earlier_model_is_one_step(office: Office) -> None:
    assert (office.registry.champion(), office.registry.chosen_by()) == (None, None)
    office.publish(uplift=1.0)
    first, second = office.train(), office.train(code="0.1.1+test")
    assert (first.registered, second.registered) != (None, None)
    assert office.registry.champion_name() == "demand-forecast/2"
    office.registry.choose(1, "planner")
    champion = office.registry.champion()
    assert champion is not None
    assert first.registered is not None
    assert (champion.version, champion.run_id) == (1, first.registered.run_id)
    with pytest.raises(ForecastError, match="there is no version 7 of demand-forecast"):
        office.registry.choose(7, "somebody else")
    assert office.registry.champion_name() == "demand-forecast/1"
    assert office.registry.chosen_by() == "planner"


def test_what_a_person_chose_stands_until_they_say_otherwise(office: Office) -> None:
    """Every Monday trains before it forecasts, so a choice that gave way would never matter."""
    registry = office.registry
    registry.choose(None, "planner")
    office.publish(uplift=1.0)
    training = office.train()
    assert "demand-forecast/1 is not used, planner has chosen by hand" in training.decision
    assert (training.is_used, registry.champion_name()) == (False, None)
    registry.choose(1, "planner")
    early = date(2025, 3, 3)
    office.publish(uplift=1.0, as_of=early)
    assert office.train(early).registered is None
    assert registry.champion_name() == "demand-forecast/1", "too little history changes nothing"
    registry.ask_backtest_again()
    registry.ask_backtest_again()
    assert (registry.chosen_by(), registry.champion_name()) == (None, "demand-forecast/1")
    assert office.train(code="0.1.1+test").is_used
    assert registry.champion_name() == "demand-forecast/2"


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
    office.registry.choose(None, "Olena")
    office.train(code="0.1.1+test")
    assert (office.registry.champion(), office.registry.chosen_by()) == (None, "Olena")
    office.registry.ask_backtest_again()
    assert office.train(code="0.1.2+test").is_used
    assert (office.registry.champion_name() or "").endswith("/3")
    assert not (tmp_path / "unused").exists()
