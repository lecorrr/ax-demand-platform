"""Dagster: what runs when, and what depends on what. What a step does is in `platform.py`.

A partition is a business day. It is landed at 05:00 of the next day, once the tills have reported,
and it can be landed on that night only: AX says what is there now and not what was there before.
"""

import contextlib
import json
import os
import signal
import sys
from collections.abc import Generator, Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, NoReturn

import dagster as dg
from dagster_dbt import DbtCliResource, dbt_assets
from sqlalchemy.exc import SQLAlchemyError

from axdemand.config import load_settings
from axdemand.contracts import ax_tables
from axdemand.errors import (
    BigQueryError,
    BucketError,
    RecordsError,
    SourceError,
    WarehouseError,
)
from axdemand.folders import folder_lock
from axdemand.nights import KYIV, LANDING_AT, ONE_DAY, is_week_start
from axdemand.platform import ChecksFailed, Platform
from axdemand.quality.steps import BUILD, Missed
from axdemand.warehouse import CHECK_TABLES, MAKE_TABLES, Finding

LANDING, PUBLISHED = "landing", "published"
TRY_AGAIN = dg.RetryPolicy(max_retries=2, delay=120, backoff=dg.Backoff.EXPONENTIAL)
WRAPPERS = ("DagsterExecutionStepExecutionError", "Failure")


@dg.definitions
def definitions() -> dg.Definitions:
    """What `dagster` loads. The settings are read when it does, not when this file is imported."""
    return build_definitions(Platform(load_settings()))


def night_of(partition: str) -> date:
    """The night a business day is landed on."""
    return date.fromisoformat(partition) + ONE_DAY


def business_day_of(night: date) -> str:
    """The partition a night lands."""
    return (night - ONE_DAY).isoformat()


def build_definitions(platform: Platform) -> dg.Definitions:
    """Every asset, job and schedule, for one installation."""
    days = dg.DailyPartitionsDefinition(
        start_date=platform.first_day.isoformat(),
        timezone=str(KYIV),
        hour_offset=LANDING_AT.hour,
    )
    landing = [_ax_asset(platform, days), _carrier_asset(platform, days)]
    warehouse = _warehouse_asset(platform, days)
    published = _published_assets(platform)
    nightly = dg.define_asset_job(
        "nightly",
        dg.AssetSelection.groups(LANDING) | dg.AssetSelection.assets(warehouse),
        description="Land the last business day and rebuild the warehouse. Tuesday to Sunday.",
    )
    monday = dg.define_asset_job(
        "monday",
        dg.AssetSelection.all(),
        description="The nightly work, then the dataset, the model and the forecast of the week.",
    )
    only_landing = dg.define_asset_job(
        "landing",
        dg.AssetSelection.groups(LANDING),
        description="Only bring the sources into the lake, when the warehouse can wait.",
    )
    publish = dg.define_asset_job(
        "publish",
        dg.AssetSelection.groups(PUBLISHED),
        description="Publish what the warehouse holds, once an incident is resolved by hand.",
    )
    return dg.Definitions(
        assets=[*landing, warehouse, *published],
        jobs=[nightly, monday, only_landing, publish],
        schedules=[
            _schedule(platform, nightly, "0,2,3,4,5,6"),
            _schedule(platform, monday, "1"),
        ],
        resources={
            "dbt": DbtCliResource(
                # The dbt of this environment, whether or not the environment is activated.
                dbt_executable=os.fspath(Path(sys.executable).with_name("dbt")),
                project_dir=os.fspath(platform.settings.dbt_dir),
                profiles_dir=os.fspath(platform.settings.dbt_dir),
            )
        },
    )


def job_for(night: date) -> str:
    """The job that belongs to a night."""
    return "monday" if is_week_start(night) else "nightly"


def _schedule(platform: Platform, job: Any, weekdays: str) -> dg.ScheduleDefinition:
    """Start a job at 05:00 in Kyiv on some days of the week."""
    lives_now = platform.settings.clock == "system"

    @dg.schedule(
        name=f"{job.name}_at_five",
        job=job,
        cron_schedule=f"{LANDING_AT.minute} {LANDING_AT.hour} * * {weekdays}",
        execution_timezone=str(KYIV),
        # The invented chain has its own calendar, which only `axd sim advance` moves.
        default_status=(
            dg.DefaultScheduleStatus.RUNNING if lives_now else dg.DefaultScheduleStatus.STOPPED
        ),
    )
    def at_five(context: dg.ScheduleEvaluationContext) -> dg.RunRequest:
        night = context.scheduled_execution_time.astimezone(KYIV).date()
        return dg.RunRequest(run_key=night.isoformat(), partition_key=business_day_of(night))

    return at_five


def _tries(platform: Platform) -> dg.RetryPolicy | None:
    """Nothing about the invented chain gets better by waiting."""
    return TRY_AGAIN if platform.settings.clock == "system" else None


@contextlib.contextmanager
def _only_silence_is_tried_again() -> Iterator[None]:
    """AX or Google may answer in two minutes. Any other error would only come again."""
    try:
        yield
    except (SourceError, BucketError, BigQueryError):
        raise
    except Exception as error:
        raise dg.Failure(str(error), allow_retries=False) from error


def _ax_asset(platform: Platform, days: dg.PartitionsDefinition[str]) -> dg.AssetsDefinition:
    names = [*ax_tables(), "landed_tables"]
    abouts = {name: table.about for name, table in ax_tables().items()}
    abouts["landed_tables"] = "Which tables a night holds, and which were read whole."

    @dg.multi_asset(
        name="ax",
        specs=[
            dg.AssetSpec(
                ["ax", name],
                description=abouts[name],
                group_name=LANDING,
                kinds={"sqlserver", "parquet"},
            )
            for name in names
        ],
        partitions_def=days,
        retry_policy=_tries(platform),
        # Everything is read in one snapshot, so one table alone cannot be landed.
        can_subset=False,
    )
    def ax(context: dg.AssetExecutionContext) -> Iterator[dg.MaterializeResult]:
        with _only_silence_is_tried_again():
            manifest = platform.land_ax(night_of(context.partition_key))
        for name in names:
            table = manifest.tables[name]
            metadata: dict[str, Any] = {
                "rows": table.rows,
                "read": table.mode,
                "version": manifest.position.version if manifest.position else None,
            }
            if table.reason:
                metadata["why_whole"] = table.reason
            yield dg.MaterializeResult(asset_key=["ax", name], metadata=metadata)

    return ax


def _carrier_asset(platform: Platform, days: dg.PartitionsDefinition[str]) -> dg.AssetsDefinition:
    @dg.asset(
        key=["carrier", "shipments"],
        description="What the carrier says about deliveries from abroad.",
        group_name=LANDING,
        kinds={"api", "parquet"},
        partitions_def=days,
        retry_policy=_tries(platform),
        check_specs=[
            dg.AssetCheckSpec(
                "carrier_answers",
                asset=["carrier", "shipments"],
                description="When it does not, the night goes on with the shipments known before.",
            )
        ],
    )
    def shipments(context: dg.AssetExecutionContext) -> dg.MaterializeResult:
        with _only_silence_is_tried_again():
            landed = platform.land_carrier(night_of(context.partition_key))
        if isinstance(landed, Missed):
            return dg.MaterializeResult(check_results=[_warning(landed)])
        return dg.MaterializeResult(
            metadata={"rows": landed.tables["shipments"].rows},
            check_results=[dg.AssetCheckResult(passed=True)],
        )

    return shipments


def _warning(missed: Missed) -> dg.AssetCheckResult:
    """The night goes on, and Dagster's page shows without which step."""
    return dg.AssetCheckResult(
        passed=False, severity=dg.AssetCheckSeverity.WARN, description=missed.why
    )


def _warehouse_asset(platform: Platform, days: dg.PartitionsDefinition[str]) -> dg.AssetsDefinition:
    @dbt_assets(
        manifest=platform.warehouse.manifest, name="warehouse", retry_policy=_tries(platform)
    )
    def warehouse(context: dg.AssetExecutionContext, dbt: DbtCliResource) -> Iterator[Any]:
        # The resource hands dbt the environment of this process and takes no other.
        os.environ.update(platform.warehouse.environment)
        # A pool of Dagster would do the same, but a run that was killed never leaves it.
        # Every model reads the lake at its own moment, and they all have to find the same nights.
        with _only_silence_is_tried_again(), platform.warehouse.lock(), platform.lake.lock():
            yield from _build(platform, context, dbt)

    return warehouse


def _build(
    platform: Platform, context: dg.AssetExecutionContext, dbt: DbtCliResource
) -> Iterator[Any]:
    """Make all tables, then check them, and fail if anything critical was found."""
    platform.check_lake()
    with platform.step(BUILD):
        night = platform.last_landed()
        platform.warehouse.prepare()
        platform.incidents.begin_build()
        failed = yield from _run_dbt(platform, context, dbt, MAKE_TABLES)
        # Without one of its tables the warehouse has nothing to say to most checks.
        if not failed:
            failed = yield from _run_dbt(platform, context, dbt, CHECK_TABLES)
            platform.incidents.end_build(night)
    if failed:
        raise ChecksFailed(failed)


def _run_dbt(
    platform: Platform,
    context: dg.AssetExecutionContext,
    dbt: DbtCliResource,
    command: tuple[str, ...],
) -> Generator[Any, None, list[Finding]]:
    """Take what dbt found into the incident book, and return what of it is critical."""
    target = platform.warehouse.target / "build"
    results = target / "run_results.json"
    # What is there after a run that broke off must not be the outcome of the one before.
    results.unlink(missing_ok=True)
    run = dbt.cli(
        [*command, *platform.warehouse.variables],
        context=context,
        target_path=target,
        raise_on_error=False,
    )
    yield from run.stream()
    if not results.is_file():
        raise WarehouseError(f"dbt {command[0]} broke off: {run.get_error()}")
    outcome = json.loads(results.read_text(encoding="utf-8"))
    failed = platform.record_checks(platform.night, outcome)
    if not failed and not run.is_successful():
        raise WarehouseError(f"dbt {command[0]} failed, and nothing says why: {run.get_error()}")
    return failed


def _published_assets(platform: Platform) -> list[dg.AssetsDefinition]:
    features = [dg.AssetKey(name) for name in platform.contract.tables]

    @dg.asset(deps=features, group_name=PUBLISHED, kinds={"parquet"})
    def forecast_dataset() -> dg.MaterializeResult:
        """The features and outcomes data science trains on, as files that never change."""
        manifest = platform.publish_dataset()
        folder = platform.dataset.folder_of(manifest.as_of)
        return dg.MaterializeResult(
            metadata={
                "as_of": manifest.as_of.isoformat(),
                "path": dg.MetadataValue.path(str(folder)),
                **{f"rows/{name}": table.rows for name, table in manifest.tables.items()},
            }
        )

    @dg.asset(
        deps=[forecast_dataset],
        group_name=PUBLISHED,
        kinds={"lightgbm", "mlflow"},
        check_specs=[
            dg.AssetCheckSpec(
                "training_works",
                asset="demand_model",
                description="When it does not, the forecast is made with what was in use before.",
            )
        ],
    )
    def demand_model() -> dg.MaterializeResult:
        """The correction for promotion weeks, used only when it beats the planner's rule."""
        training = platform.train()
        if isinstance(training, Missed):
            return dg.MaterializeResult(check_results=[_warning(training)])
        return dg.MaterializeResult(
            metadata={"decision": training.decision},
            check_results=[dg.AssetCheckResult(passed=True)],
        )

    @dg.asset(deps=[demand_model], group_name=PUBLISHED, kinds={"parquet"})
    def demand_forecast() -> dg.MaterializeResult:
        """Units per store, item and week, 52 weeks ahead."""
        manifest = platform.forecast()
        folder = platform.forecasts.folder_of(manifest.as_of)
        return dg.MaterializeResult(
            metadata={
                "as_of": manifest.as_of.isoformat(),
                "path": dg.MetadataValue.path(str(folder)),
                "made_by": manifest.made_from["model"],
            }
        )

    return [forecast_dataset, demand_model, demand_forecast]


# Dagster's own home, and running it ------------------------------------------------------------

HOME_SETTINGS = """\
# Written by axd. The runs of the command line and of the web server are kept here.
telemetry:
  enabled: false
"""
# To make the records takes a second.
HOME_TIMEOUT_S = 60


def prepare_home(platform: Platform) -> Path:
    """Give Dagster a folder with its records, and tell it and its children where that is."""
    home = (platform.settings.data_dir / "dagster").resolve()
    os.environ["DAGSTER_HOME"] = str(home)
    # Dagster makes its tables when it is opened for the first time. When two do that at once, one
    # of them fails, and the tables may be of no use to anybody afterwards.
    with folder_lock(home, wait_s=HOME_TIMEOUT_S), _named(home):
        settings = home / "dagster.yaml"
        if not settings.is_file():
            settings.write_text(HOME_SETTINGS, encoding="utf-8")
        with dg.DagsterInstance.get():
            pass
    return home


@contextlib.contextmanager
def _named(home: Path) -> Iterator[None]:
    """Say whose records they are when SQLite cannot use them."""
    try:
        yield
    except SQLAlchemyError as error:
        why = str(error).splitlines()[0]
        raise RecordsError(f"Dagster's records in {home} cannot be used: {why}") from error


def serve(platform: Platform, host: str, port: int) -> NoReturn:
    """Become Dagster: its web pages, and the daemon that starts what is scheduled."""
    build_definitions(platform)  # what is wrong is said here in one line, and there in a hundred
    prepare_home(platform)
    dagster = os.fspath(Path(sys.executable).with_name("dagster"))
    # What a script starts in the background ignores interrupts, and Dagster would then ignore the
    # request to stop as well.
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    where = ["--host", host, "--port", str(port)]
    os.execv(dagster, [dagster, "dev", "-m", __name__, *where])  # noqa: S606  # no shell wanted


@dataclass(frozen=True)
class Run:
    """A run that was made in this process."""

    # Why each step that failed did.
    failures: tuple[str, ...]
    # What dbt said, in full.
    output: Path

    @property
    def succeeded(self) -> bool:
        return not self.failures


def run_job(platform: Platform, job: str, *, show: bool = False) -> Run:
    """Run a job for the present night in this process.

    It is kept beside the runs Dagster starts itself, so the web page shows both.
    """
    home = prepare_home(platform)
    output = platform.settings.data_dir / "logs" / f"{platform.night}-{job}.log"
    output.parent.mkdir(parents=True, exist_ok=True)
    with (
        output.open("w", encoding="utf-8") as file,
        _named(home),
        contextlib.nullcontext() if show else contextlib.redirect_stdout(file),
    ):
        result = _execute(platform, job, "INFO" if show else "CRITICAL")
    failures = tuple(_why(event) for event in result.all_events if event.is_step_failure)
    if not result.success and not failures:
        failures = (f"the job {job} failed before any of its steps",)
    return Run(failures, output)


def _execute(platform: Platform, job: str, level: str) -> dg.ExecuteInProcessResult:
    resolved = build_definitions(platform).resolve_job_def(job)
    # What is published belongs to the newest snapshot, whatever night it is.
    is_of_a_day = resolved.partitions_def is not None
    with dg.DagsterInstance.get() as instance:
        return resolved.execute_in_process(
            instance=instance,
            partition_key=business_day_of(platform.night) if is_of_a_day else None,
            raise_on_error=False,
            run_config={"loggers": {"console": {"config": {"log_level": level}}}},
        )


def _why(event: Any) -> str:
    """The step and our own error, without what is wrapped around it for Dagster."""
    error = event.step_failure_data.error
    while error.cls_name in WRAPPERS and error.cause is not None:
        error = error.cause
    return f"{event.step_key}: {error.message.strip()}"
