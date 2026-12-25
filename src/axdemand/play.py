"""Lets the invented chain's nights pass, with the platform working through each of them."""

from collections.abc import Iterator
from datetime import date

from axdemand.nights import is_week_start
from axdemand.orchestration import Run, job_for, run_job
from axdemand.platform import Platform
from axdemand.simulator.faults import begin_next_night


def play(platform: Platform, nights: int, *, build_nightly: bool) -> Iterator[tuple[date, Run]]:
    """Work through this many nights, from the first that is not landed. Yields how each went.

    The warehouse is made anew from the lake each time, so nothing is lost when it is only built on
    Mondays, and the nights between take a second instead of half a minute.

    Days pass in the chain whatever a check says. Only a night that could not be landed is the last:
    without AX there is nothing to go on with.
    """
    for number in range(nights):
        if platform.night in platform.lake.nights("ax"):
            begin_next_night(platform.world, stand_in=platform.stand_in())
        night = platform.night
        builds = build_nightly or is_week_start(night) or number == nights - 1
        yield night, run_job(platform, job_for(night) if builds else "landing")
        if night not in platform.lake.nights("ax"):
            return
