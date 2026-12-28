"""Dagster: what it knows, what it starts when, and the jobs run in this process."""

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import dagster as dg
import pytest
from support import Chain

from axdemand import orchestration
from axdemand import play as playing
from axdemand.contracts import ax_tables
from axdemand.errors import BigQueryError, BucketError, LandingError, SourceError
from axdemand.nights import KYIV, ONE_DAY
from axdemand.orchestration import (
    TRY_AGAIN,
    Run,
    build_definitions,
    business_day_of,
    job_for,
    run_job,
)
from axdemand.quality.steps import FORECAST, TRAIN

FIRST_NIGHT = date(2026, 3, 2)
REAL = {
    "ax": "sqlserver",
    "ax_password": "x",
    "clock": "system",
    "carrier_url": "http://127.0.0.1:8765",
}


@pytest.fixture(scope="module")
def definitions(built: Chain) -> dg.Definitions:
    return build_definitions(built.platform)


# What Dagster knows ----------------------------------------------------------------------------


def test_every_table_model_and_check_is_known(built: Chain, definitions: dg.Definitions) -> None:
    graph = definitions.resolve_asset_graph()
    nodes = built.platform.warehouse.manifest["nodes"].values()
    kinds = [node["resource_type"] for node in nodes]
    landed = {f"ax/{name}" for name in ax_tables()} | {"ax/landed_tables", "carrier/shipments"}
    models = {node["name"] for node in nodes if node["resource_type"] in {"model", "seed"}}
    published = {"forecast_dataset", "demand_model", "demand_forecast"}
    known = {key.to_user_string() for key in graph.get_all_asset_keys()}
    assert known == landed | models | published
    # And one for each step the night can do without.
    besides = {"carrier_answers", "training_works"}
    assert besides < {key.name for key in graph.asset_check_keys}
    assert len(graph.asset_check_keys) == kinds.count("test") + len(besides)


@pytest.mark.parametrize(
    ("moment", "last_day"),
    [
        (datetime(2026, 3, 10, 4, 59, tzinfo=KYIV), "2026-03-08"),
        (datetime(2026, 3, 10, 5, 0, tzinfo=KYIV), "2026-03-09"),
        # The nights on which the clock changes are an hour shorter and an hour longer.
        (datetime(2026, 3, 29, 4, 59, tzinfo=KYIV), "2026-03-27"),
        (datetime(2026, 3, 29, 5, 0, tzinfo=KYIV), "2026-03-28"),
        (datetime(2026, 10, 25, 4, 59, tzinfo=KYIV), "2026-10-23"),
        (datetime(2026, 10, 25, 5, 0, tzinfo=KYIV), "2026-10-24"),
    ],
)
def test_a_day_can_be_landed_from_five_the_next_morning(
    definitions: dg.Definitions, moment: datetime, last_day: str
) -> None:
    days = definitions.resolve_job_def("nightly").partitions_def
    assert days is not None
    with dg.partition_loading_context(effective_dt=moment):
        assert days.get_last_partition_key() == last_day


def test_every_night_has_one_job(definitions: dg.Definitions) -> None:
    schedules: list[Any] = list(definitions.schedules or [])
    started = {
        weekday: schedule.job_name
        for schedule in schedules
        for weekday in schedule.cron_schedule.split()[-1].split(",")
    }
    assert len(started) == 7
    assert sum(len(one.cron_schedule.split()[-1].split(",")) for one in schedules) == 7
    for days in range(7):
        night = FIRST_NIGHT + days * ONE_DAY
        assert started[str(night.isoweekday() % 7)] == job_for(night), night


@pytest.mark.parametrize(
    ("moment", "day"),
    [
        # 05:00 in Kyiv is 03:00 UTC in winter and 02:00 in summer.
        (datetime(2026, 1, 13, 3, 0, tzinfo=UTC), "2026-01-12"),
        (datetime(2026, 7, 14, 2, 0, tzinfo=UTC), "2026-07-13"),
    ],
)
def test_a_schedule_starts_the_day_that_is_over(
    definitions: dg.Definitions, moment: datetime, day: str
) -> None:
    schedule: Any = next(iter(definitions.schedules or []))
    request = schedule(dg.build_schedule_context(scheduled_execution_time=moment))
    assert request.partition_key == day


def test_a_real_installation_runs_by_itself_and_tries_again(
    tmp_path: Path, definitions: dg.Definitions
) -> None:
    """The invented chain does neither: nothing there gets better by waiting."""

    def settings_of(definitions: dg.Definitions) -> tuple[set[Any], Any]:
        schedules: list[Any] = list(definitions.schedules or [])
        assets: list[Any] = list(definitions.assets or [])
        landing = next(asset.node_def for asset in assets if asset.node_def.name == "ax")
        return {schedule.default_status for schedule in schedules}, landing.retry_policy

    real = Chain.at(tmp_path / "real", **REAL)
    running, stopped = dg.DefaultScheduleStatus.RUNNING, dg.DefaultScheduleStatus.STOPPED
    assert settings_of(build_definitions(real.platform)) == ({running}, TRY_AGAIN)
    assert settings_of(definitions) == ({stopped}, None)


def test_only_a_service_that_does_not_answer_is_asked_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(orchestration, "TRY_AGAIN", dg.RetryPolicy(max_retries=2))
    platform = Chain.at(tmp_path, **REAL).platform
    job = build_definitions(platform).resolve_job_def("nightly")
    steps = {"ax": "land_ax", "carrier__shipments": "land_carrier", "warehouse": "check_lake"}
    answered = ((SourceError, 3), (BucketError, 3), (BigQueryError, 3), (LandingError, 1))
    for error, times in answered:
        for step, method in steps.items():
            answers = Mock(side_effect=error("no answer"))
            monkeypatch.setattr(platform, method, answers)
            with dg.DagsterInstance.ephemeral() as instance:
                result = job.execute_in_process(
                    instance=instance,
                    partition_key=business_day_of(platform.night),
                    op_selection=[step],
                    raise_on_error=False,
                )
            assert (result.success, answers.call_count) == (False, times), (step, error)


# The jobs --------------------------------------------------------------------------------------


def test_monday_goes_from_the_sources_to_the_forecast_and_twice_changes_nothing(
    chain: Chain,
) -> None:
    platform = chain.platform
    for _ in range(2):
        run = run_job(platform, "monday")
        assert run.failures == ()
        assert chain.open_incidents() == {}
        assert platform.dataset.dates() == platform.forecasts.dates() == [FIRST_NIGHT]
    forecast = platform.forecasts.manifest(FIRST_NIGHT)
    assert forecast.made_from["model"] == "planner's rule alone", "half a year is too little"
    assert forecast.made_from["dataset_digest"] == platform.dataset.manifest(FIRST_NIGHT).digest
    series = chain.rows("select count(*) from demand_features where as_of = '2026-03-02'")
    assert forecast.tables["demand_forecast"].rows == series[0][0] * 52


def test_a_training_that_fails_does_not_keep_the_forecast_back(
    chain: Chain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Planners get theirs, made with what was in use before, and data science gets an incident."""

    def out_of_memory(*_: Any, **__: Any) -> None:
        raise MemoryError("no room for the training rows")

    platform = chain.platform
    with monkeypatch.context() as patch:
        patch.setattr("axdemand.platform.train", out_of_memory)
        assert run_job(platform, "monday").failures == ()
    (incident,) = platform.incidents.open()
    assert (incident.check, incident.is_critical) == (TRAIN.name, False)
    assert incident.message == "MemoryError: no room for the training rows"
    assert platform.forecasts.dates() == [FIRST_NIGHT]
    assert run_job(platform, "publish").failures == ()
    assert platform.incidents.open() == []


def test_without_mlflow_there_is_a_dataset_and_no_forecast(
    chain: Chain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What is published stays, so a forecast must not be made without the model that is in use."""
    monkeypatch.setenv("MLFLOW_HTTP_REQUEST_MAX_RETRIES", "0")
    chain.land()
    chain.build()
    data = chain.platform.settings.data_dir
    without = Chain.at(data, mlflow_tracking_uri="http://127.0.0.1:9").platform
    (failure,) = run_job(without, "publish").failures
    assert failure.startswith("demand_forecast: axdemand.errors.ForecastError: MLflow: ")
    assert without.dataset.dates() == [FIRST_NIGHT]
    assert without.forecasts.dates() == []
    severities = {name: one.is_critical for name, one in chain.open_incidents().items()}
    assert severities == {TRAIN.name: False, FORECAST.name: True}
    assert run_job(chain.platform, "publish").failures == ()
    assert chain.platform.forecasts.dates() == [FIRST_NIGHT]
    assert chain.open_incidents() == {}


def test_a_known_difference_can_be_accepted_by_hand(chain: Chain) -> None:
    """Otherwise one drifted balance in AX would keep every forecast from the planners."""
    platform = chain.platform
    chain.land()
    chain.next_night("balance-drift")
    chain.build()
    run = run_job(platform, "publish")
    assert "nothing is published while critical incidents are open" in run.failures[0]
    assert platform.dataset.dates() == []
    drifted = next(one for one in platform.incidents.open() if one.runbook.startswith("stock"))
    platform.incidents.resolve(drifted.id, platform.night, "planner", "one item, one store")
    assert run_job(platform, "publish").failures == ()
    assert platform.dataset.dates() == platform.forecasts.dates() == [FIRST_NIGHT]


def test_a_day_that_is_over_cannot_be_landed_any_more(chain: Chain) -> None:
    """AX says what is there now. Trying again would not help, and it is no trouble of the data."""
    chain.next_night()
    job = build_definitions(chain.platform).resolve_job_def("landing")
    with dg.DagsterInstance.ephemeral() as instance:
        result = job.execute_in_process(
            instance=instance,
            partition_key=business_day_of(FIRST_NIGHT + 3 * ONE_DAY),
            raise_on_error=False,
        )
    assert not result.success
    failure = next(event for event in result.all_events if event.is_step_failure)
    assert "it is night 2026-03-03, and rows read now" in str(failure.step_failure_data.error)
    assert not [event for event in result.all_events if event.is_step_up_for_retry]
    assert chain.open_incidents() == {}


def test_play_goes_on_from_the_first_night_that_is_not_landed(
    chain: Chain, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = []

    def land_only(_platform: Any, job: str) -> Run:
        chain.land()
        jobs.append(job)
        return Run(failures=(), output=Path())

    monkeypatch.setattr(playing, "run_job", land_only)
    first = [night for night, _ in playing.play(chain.platform, 3, build_nightly=False)]
    assert first == [FIRST_NIGHT + days * ONE_DAY for days in range(3)]
    assert jobs == ["monday", "landing", "nightly"], "the last night is always built"
    more = [night for night, _ in playing.play(chain.platform, 5, build_nightly=True)]
    assert more == [FIRST_NIGHT + days * ONE_DAY for days in range(3, 8)]
    assert jobs[3:] == ["nightly"] * 4 + ["monday"]
