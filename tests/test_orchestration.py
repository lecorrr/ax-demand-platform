"""Dagster: what it knows, what it starts when, and the jobs run in this process."""

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import dagster as dg
import pytest
from support import Chain

from axdemand.contracts import ax_tables
from axdemand.nights import KYIV, ONE_DAY
from axdemand.orchestration import (
    TRY_AGAIN,
    build_definitions,
    business_day_of,
    run_job,
)

FIRST_NIGHT = date(2026, 3, 2)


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
    known = {key.to_user_string() for key in graph.get_all_asset_keys()}
    assert known == landed | models
    # And one for the step the night can do without.
    assert "carrier_answers" in {key.name for key in graph.asset_check_keys}
    assert len(graph.asset_check_keys) == kinds.count("test") + 1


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

    real = Chain.at(tmp_path / "real", ax="sqlserver", ax_password="x", clock="system")
    running, stopped = dg.DefaultScheduleStatus.RUNNING, dg.DefaultScheduleStatus.STOPPED
    assert settings_of(build_definitions(real.platform)) == ({running}, TRY_AGAIN)
    assert settings_of(definitions) == ({stopped}, None)


# The jobs --------------------------------------------------------------------------------------


def test_a_night_lands_and_builds_and_twice_changes_nothing(chain: Chain) -> None:
    for _ in range(2):
        assert run_job(chain.platform, "nightly").failures == ()
        assert chain.open_incidents() == {}
        assert chain.platform.warehouse.built_on == FIRST_NIGHT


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
