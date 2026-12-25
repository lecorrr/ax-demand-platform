"""Wiring: which implementation of each part is used, and the steps of a night.

The settings decide here and nowhere else.
"""

from datetime import date
from functools import cached_property

from axdemand.config import Settings
from axdemand.contracts import ax_tables
from axdemand.landing import Lake, Manifest, land_ax
from axdemand.nights import Clock, SystemClock, tonight
from axdemand.simulator.replay import ReplayAx
from axdemand.simulator.world import SimulatedClock, World
from axdemand.sources.ax import AxSource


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

    # What time it is --------------------------------------------------------------------------

    @property
    def night(self) -> date:
        """The night a landing now belongs to."""
        return tonight(self.clock.now())

    # The sources ------------------------------------------------------------------------------

    @cached_property
    def ax(self) -> AxSource:
        return ReplayAx(self.world, self.clock)

    # The steps of a night ---------------------------------------------------------------------

    def land_ax(self, night: date) -> Manifest:
        """Bring the night's changes of AX into the lake."""
        tables = list(ax_tables().values())
        return land_ax(self.ax, tables, self.lake, night, self.clock)
