"""The steps of a night, and what it means when one of them fails."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Step:
    """A step as the incident book knows it."""

    name: str
    runbook: str
    owner: str = "demand_data"


@dataclass(frozen=True)
class Missed:
    """A step that has failed and that the night can do without. An incident warns of it."""

    why: str


LAND_AX = Step("AX is landed", "ax-not-landed")
LAND_CARRIER = Step("the carrier's shipments are landed", "carrier-down", owner="logistics")
BUILD = Step("the warehouse is built", "warehouse-not-built")
