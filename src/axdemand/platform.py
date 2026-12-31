"""Wiring: which implementation of each part is used, and the steps of a night.

The settings decide here and nowhere else. Dagster and the command line both work through this
class, so a step does the same thing whoever starts it.
"""

import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from functools import cached_property
from importlib.metadata import version
from pathlib import Path
from typing import Any

from pydantic import SecretStr

from axdemand.bigquery import GoogleBigQuery
from axdemand.bucket import GoogleBucket
from axdemand.catalogue import CatalogueFiles, DatasetContract
from axdemand.cloud_lake import CloudLake
from axdemand.cloud_warehouse import GB, CloudWarehouse
from axdemand.compare import Comparison, compare
from axdemand.config import PROJECT_ROOT, Settings
from axdemand.contracts import ax_tables
from axdemand.datasets import (
    DATASET,
    FORECAST,
    Provenance,
    PublishedDataset,
    PublishedManifest,
    publish_forecast_dataset,
)
from axdemand.errors import (
    ConfigError,
    DatasetError,
    LandingError,
    QualityError,
    SimulationError,
    SourceError,
    WarehouseError,
    WrongNight,
)
from axdemand.folders import folder_lock
from axdemand.lake import SOURCES, Lake, Manifest, check_lake
from axdemand.landing import land_ax, land_carrier
from axdemand.ml.forecasting import Training, publish_forecast, train
from axdemand.ml.registry import ModelRegistry
from axdemand.nights import Clock, SystemClock, tonight
from axdemand.quality import Incidents, steps
from axdemand.quality.steps import LAND_AX, LAND_CARRIER, PUBLISH, TRAIN, Missed, Step
from axdemand.simulator.carrier_api import CarrierStandIn
from axdemand.simulator.replay import ReplayAx
from axdemand.simulator.sqlserver import AxStandIn
from axdemand.simulator.world import SimulatedClock, World
from axdemand.sources.ax import AxSource, SqlServerAx, SqlServerDatabase
from axdemand.sources.carrier import CarrierClient
from axdemand.warehouse import ONLY_TABLES, Finding, Warehouse, findings

FORECAST_VERSION = 1
TRAINING_TIMEOUT_S = 3600


class Platform:
    """Every part of the platform, put together for one installation."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        data = settings.data_dir
        self.world = World(data / "sim")
        self.clock: Clock = (
            SimulatedClock(self.world) if settings.clock == "simulated" else SystemClock()
        )
        self.lake = _lake(settings)
        self.warehouse = _warehouse(settings, self.lake)
        self.incidents = Incidents(data / "incidents.db", self.warehouse.name)
        self.registry = ModelRegistry(settings.mlflow_tracking_uri, data / "mlflow")
        self.catalogue = CatalogueFiles(
            contract=settings.dbt_dir / "contracts" / "forecast_dataset.json",
            page=PROJECT_ROOT / "docs" / "catalogue.md",
        )

    # What time it is, and what the code is ----------------------------------------------------

    @property
    def night(self) -> date:
        """The night a landing now belongs to."""
        return tonight(self.clock.now())

    @property
    def first_day(self) -> date:
        """The business day of the first landing: the first partition in Dagster."""
        nights = self.lake.nights("ax")
        return (nights[0] if nights else self.night) - timedelta(days=1)

    @property
    def code(self) -> str:
        """Version and commit of this code."""
        return f"{version('ax-demand-platform')}+{self.settings.commit or 'unknown'}"

    # The sources ------------------------------------------------------------------------------

    @cached_property
    def ax(self) -> AxSource:
        settings = self.settings
        if settings.ax == "replay":
            return ReplayAx(self.world, self.clock)
        return SqlServerAx(
            self._database(settings.ax_user, settings.ax_password), settings.ax_company
        )

    def _database(self, user: str, password: SecretStr) -> SqlServerDatabase:
        settings = self.settings
        return SqlServerDatabase(
            server=settings.ax_server,
            port=settings.ax_port,
            name=settings.ax_database,
            user=user,
            password=password.get_secret_value(),
            trust_certificate=settings.ax_trust_certificate,
        )

    def stand_in(self) -> AxStandIn | None:
        """The SQL Server the invented chain lives in, when the settings say it does."""
        if self.settings.ax == "replay":
            return None
        if self.settings.clock != "simulated":
            raise SimulationError(
                "AXD_CLOCK=system is for a real AX, and axd never writes into one"
            )
        if not self.settings.sim_sa_password.get_secret_value():
            raise SimulationError("the chain's SQL Server needs AXD_SIM_SA_PASSWORD")
        admin = self._database("sa", self.settings.sim_sa_password)
        return AxStandIn(self.world, list(ax_tables().values()), admin)

    @cached_property
    def carrier(self) -> CarrierClient:
        if self.settings.carrier_url:
            return CarrierClient(self.settings.carrier_url)
        stand_in = CarrierStandIn(self.world, self.clock)
        # Inside the process nothing gets better by waiting.
        return CarrierClient("http://carrier.invalid", stand_in.transport(), lambda _seconds: None)

    # The steps of a night ---------------------------------------------------------------------

    def land_ax(self, night: date) -> Manifest:
        """Bring the night's changes of AX into the lake."""
        with self.step(LAND_AX):
            tables = list(ax_tables().values())
            return land_ax(self.ax, tables, self.lake, night, self.clock)

    def land_carrier(self, night: date) -> Manifest | Missed:
        """Bring the carrier's shipments. When it does not answer, those known before will do.

        Its delivery dates are worth having and nothing a forecast waits for. What changed
        meanwhile comes with the next landing. Only the first one has nothing to go on with.
        """
        spared = (SourceError,) if self.lake.last("carrier") else ()
        try:
            with self.step(LAND_CARRIER, spared):
                return land_carrier(self.carrier, self.lake, night, self.clock)
        except spared as error:
            return Missed(str(error))

    def check_lake(self) -> None:
        """Make sure that every night ever landed is there, as it was written.

        A damaged file can still be read, and gives other numbers.
        """
        with self.step(steps.CHECK_LAKE):
            for source in SOURCES:
                check_lake(self.lake, source)

    def last_landed(self) -> date:
        """The night the warehouse is made of."""
        last = self.lake.last("ax")
        if last is None:
            raise LandingError("nothing of AX has been landed yet")
        return last.night

    def record_checks(self, night: date, run_results: dict[str, Any]) -> list[Finding]:
        """Take what a dbt run found into the incident book. Returns the failed critical checks."""
        self.warehouse.note(run_results)
        found = findings(self.warehouse, run_results)
        self.incidents.record(night, found)
        return [finding for finding in found if finding.is_critical and not finding.passed]

    def publish_dataset(self) -> PublishedManifest:
        """Publish the newest snapshot for data science, unless the data is known to be wrong.

        No build may start meanwhile: what was found sound would no longer be what is read.
        """
        with self.step(PUBLISH), self.warehouse.lock():
            night = self.require_sound_data()
            provenance = Provenance(self.clock.now(), self._made_from(night))
            return publish_forecast_dataset(
                self.warehouse, self.contract, self.published, provenance
            )

    def train(self) -> Training | Missed:
        """Train a model on the newest dataset and decide whether it is used.

        Whatever goes wrong here, the forecast can be made with what was in use before. A second
        training waits: it would register the same model twice.
        """
        folder = self.settings.data_dir / "mlflow"
        try:
            with self.step(TRAIN, (Exception,)), folder_lock(folder, wait_s=TRAINING_TIMEOUT_S):
                as_of = self.dataset.newest()
                threads = self.settings.model_threads
                return train(self.dataset, as_of, self.registry, threads=threads, code=self.code)
        except Exception as error:  # noqa: BLE001  # the incident has it
            return Missed(str(error))

    def forecast(self) -> PublishedManifest:
        """Publish the forecast of the newest dataset."""
        with self.step(steps.FORECAST):
            return publish_forecast(
                self.dataset,
                self.forecasts,
                self.dataset.newest(),
                self.registry.champion(),
                Provenance(self.clock.now(), {"code": self.code}),
            )

    @contextmanager
    def compare(self) -> Iterator[Iterator[Comparison]]:
        """Build the same nights in DuckDB too, and set its tables beside those in BigQuery."""
        if self.settings.warehouse == "duckdb":
            raise ConfigError("AXD_WAREHOUSE is duckdb, so there is nothing to compare it with")
        with self.warehouse.lock(), self.lake.lock():
            night = self.last_landed()
            if self.incidents.built_on != night:
                raise WarehouseError(
                    f"what is in BigQuery was not built of the last landed night, {night}:"
                    " run `axd night` first"
                )
            self.check_lake()
            here = _in_duckdb(self.settings)
            here.prepare()
            here.dbt(*ONLY_TABLES)
            yield compare(here, self.warehouse)

    # What is published ------------------------------------------------------------------------

    @property
    def published(self) -> Path:
        return self.settings.data_dir / "published"

    @cached_property
    def contract(self) -> DatasetContract:
        return DatasetContract.load(self.catalogue.contract)

    @property
    def dataset(self) -> PublishedDataset:
        return PublishedDataset(self.published, DATASET, self.contract.version)

    @property
    def forecasts(self) -> PublishedDataset:
        return PublishedDataset(self.published, FORECAST, FORECAST_VERSION)

    def _made_from(self, night: date) -> dict[str, str]:
        """How far AX had been read when the warehouse was built, and with which code.

        A later night may have been landed since. The carrier has no part in the dataset.
        """
        position = self.lake.manifest("ax", night).position
        version_read = f", version {position.version}" if position else ""
        return {"code": self.code, "ax": f"night {night}{version_read}"}

    def reset(self) -> None:
        """Delete all that was made from an invented chain, before another one takes its place."""
        if self.settings.clock != "simulated":
            raise SimulationError("only what was made from an invented chain is ever deleted")
        self.lake.clear()
        for name in ("published", "mlflow", "dagster", "dbt"):
            shutil.rmtree(self.settings.data_dir / name, ignore_errors=True)
        for name in ("warehouse.duckdb", "incidents.db"):
            (self.settings.data_dir / name).unlink(missing_ok=True)

    # Incidents --------------------------------------------------------------------------------

    def require_sound_data(self) -> date:
        """Raise DatasetError unless the warehouse is whole and nothing critical is known of it.

        Returns the night it is of.
        """
        built_on = self.incidents.built_on
        if built_on is None:
            raise DatasetError("the warehouse was not built to its end: run `axd night` again")
        later = {step.name for step in steps.STEPS if not step.is_about_data}
        blocking = [
            incident
            for incident in self.incidents.open()
            if incident.is_critical and incident.check not in later
        ]
        if blocking:
            named = "; ".join(f"#{incident.id} {incident.check}" for incident in blocking)
            raise DatasetError(f"nothing is published while critical incidents are open: {named}")
        return built_on

    @contextmanager
    def step(self, step: Step, spared: tuple[type[Exception], ...] = ()) -> Iterator[None]:
        """Do a step of the night. If it fails there is an incident about it, until it works.

        After an error that is spared the night can go on, and the incident only warns.
        """
        try:
            yield
        except WrongNight:
            raise
        except Exception as error:
            self._record(step, error, is_critical=not isinstance(error, spared))
            raise
        self._record(step)

    def _record(
        self, step: Step, error: Exception | None = None, *, is_critical: bool = True
    ) -> None:
        finding = Finding(
            check=step.name,
            is_critical=is_critical,
            passed=error is None,
            owner=step.owner,
            runbook=step.runbook,
            failures=0 if error is None else 1,
            message="" if error is None else f"{type(error).__name__}: {error}",
            sample=[],
        )
        self.incidents.record(self.night, [finding])


def _lake(settings: Settings) -> Lake:
    folder = settings.data_dir / "lake"
    if not settings.lake:
        return Lake(folder)
    return CloudLake(folder, GoogleBucket(settings.lake, settings.lake_account))


def _in_duckdb(settings: Settings) -> Warehouse:
    return Warehouse(
        settings.dbt_dir,
        settings.data_dir,
        settings.days_before_first_snapshot,
        settings.memory_limit,
    )


def _warehouse(settings: Settings, lake: Lake) -> Warehouse:
    here = _in_duckdb(settings)
    if settings.warehouse == "duckdb":
        return here
    project, location = settings.bigquery_project, settings.bigquery_location
    account, max_gb = settings.bigquery_account, settings.bigquery_max_gb
    return CloudWarehouse(
        here.dbt_dir,
        here.data_dir,
        here.days_before_first_snapshot,
        here.memory_limit,
        lake=lake,
        bigquery=GoogleBigQuery(project, location, max_gb * GB, account),
        project=project,
        dataset=settings.bigquery_dataset,
        location=location,
        account=account,
        max_gb=max_gb,
    )


class ChecksFailed(QualityError):
    """Critical checks failed, so what depends on the data must not go on."""

    def __init__(self, failed: list[Finding]) -> None:
        named = ", ".join(finding.check for finding in failed)
        super().__init__(f"critical checks failed: {named}. See `axd incidents list`.")
