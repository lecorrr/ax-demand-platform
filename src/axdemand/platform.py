"""Wiring: which implementation of each part is used, and the steps of a night.

The settings decide here and nowhere else.
"""

from datetime import date
from functools import cached_property
from typing import Any

from pydantic import SecretStr

from axdemand.config import Settings
from axdemand.contracts import ax_tables
from axdemand.landing import Lake, Manifest, land_ax, land_carrier
from axdemand.nights import Clock, SystemClock, tonight
from axdemand.quality import Incidents
from axdemand.simulator.carrier_api import CarrierStandIn
from axdemand.simulator.replay import ReplayAx
from axdemand.simulator.world import SimulatedClock, World
from axdemand.sources.ax import AxSource, SqlServerAx, SqlServerDatabase
from axdemand.sources.carrier import CarrierClient
from axdemand.warehouse import Finding, Warehouse, findings


class Platform:
    """Every part of the platform, put together for one installation."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        data = settings.data_dir
        self.world = World(data / "sim")
        self.clock: Clock = (
            SimulatedClock(self.world) if settings.clock == "simulated" else SystemClock()
        )
        self.lake = Lake(data / "lake")
        self.warehouse = Warehouse(settings.dbt_dir, data, settings.days_before_first_snapshot)
        self.incidents = Incidents(data / "incidents.db")

    # What time it is --------------------------------------------------------------------------

    @property
    def night(self) -> date:
        """The night a landing now belongs to."""
        return tonight(self.clock.now())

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
        tables = list(ax_tables().values())
        return land_ax(self.ax, tables, self.lake, night, self.clock)

    def land_carrier(self, night: date) -> Manifest:
        """Bring the shipments that are new or changed at the carrier."""
        return land_carrier(self.carrier, self.lake, night, self.clock)

    def record_checks(self, night: date, run_results: dict[str, Any]) -> list[Finding]:
        """Take what a dbt run found into the incident book. Returns the failed critical checks."""
        found = findings(self.warehouse, run_results)
        self.incidents.record(night, found)
        return [finding for finding in found if finding.is_critical and not finding.passed]
