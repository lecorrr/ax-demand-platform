"""The steps of a night, and what it means when one of them fails."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Step:
    """A step as the incident book knows it. `runbook` is a section of docs/runbook.md."""

    name: str
    runbook: str
    owner: str = "demand_data"
    # Whether the data itself is in doubt while the step fails, so that nothing is published.
    is_about_data: bool = True


@dataclass(frozen=True)
class Missed:
    """A step that has failed and that the night can do without. An incident warns of it."""

    why: str


LAND_AX = Step("AX is landed", "ax-not-landed")
LAND_CARRIER = Step("the carrier's shipments are landed", "carrier-down", owner="logistics")
CHECK_LAKE = Step("the lake is as it was landed", "lake-damaged")
BUILD = Step("the warehouse is built", "warehouse-not-built")
PUBLISH = Step("the dataset is published", "dataset-not-published", is_about_data=False)
TRAIN = Step("a model is trained", "model-not-trained", "data_science", is_about_data=False)
FORECAST = Step(
    "the forecast is published", "forecast-not-published", "data_science", is_about_data=False
)

STEPS = (LAND_AX, LAND_CARRIER, CHECK_LAKE, BUILD, PUBLISH, TRAIN, FORECAST)
