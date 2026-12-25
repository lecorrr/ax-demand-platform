"""From the published tables to the rows a forecast works on."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from importlib.resources import files

import duckdb
import numpy as np
import pyarrow as pa
from numpy.typing import NDArray

from axdemand.datasets import PublishedDataset
from axdemand.errors import ForecastError

Floats = NDArray[np.float64]

HORIZON_WEEKS = 52
TABLES = ("demand_features", "demand_targets", "demand_season", "promotion_plan")
Tables = dict[str, pa.Table]


def read_dataset(dataset: PublishedDataset, as_of: date) -> Tables:
    """The published dataset of one date, each file checked against its manifest."""
    return {name: dataset.read(as_of, name) for name in TABLES}


@dataclass(frozen=True)
class Rows:
    """Rows of the design, and what the week turned out to be where that is known."""

    table: pa.Table

    def __len__(self) -> int:
        return int(self.table.num_rows)

    def column(self, name: str) -> Floats:
        """A numeric column; what is missing is NaN."""
        values = self.table[name].cast(pa.float64()).to_numpy(zero_copy_only=False)
        return np.asarray(values, dtype=np.float64)

    def where(self, chosen: NDArray[np.bool_]) -> "Rows":
        """Some of the rows."""
        return Rows(self.table.filter(pa.array(chosen)))

    @property
    def rule_units(self) -> Floats:
        """The planner's rule: units a week if the item can be bought all week."""
        return self.column("rule_units")

    @property
    def is_promoted(self) -> NDArray[np.bool_]:
        """Whether a promotion was planned for the week when the forecast was made."""
        return self.column("promotion_days") > 0


def design(
    tables: Tables,
    dates: Iterable[date],
    horizons: Iterable[int] = range(1, HORIZON_WEEKS + 1),
    *,
    only_promoted: bool = False,
) -> Rows:
    """The rows for these snapshots and weeks ahead."""
    wanted, weeks = sorted(set(dates)), sorted(set(horizons))
    if not wanted or not weeks or not 1 <= weeks[0] <= weeks[-1] <= HORIZON_WEEKS:
        raise ForecastError(f"needs snapshots, and weeks ahead from 1 to {HORIZON_WEEKS}")
    query = files(__package__).joinpath("design.sql").read_text(encoding="utf-8")
    # One thread adds up in one order, so the same tables make the same rows to the last bit.
    with duckdb.connect(config={"threads": 1}) as connection:
        for name, table in tables.items():
            connection.register(name, table)
        connection.register("wanted", pa.table({"as_of": pa.array(wanted, pa.date32())}))
        connection.register("horizons", pa.table({"horizon_week": pa.array(weeks, pa.int64())}))
        rows = Rows(connection.sql(query, params={"only_promoted": only_promoted}).to_arrow_table())
    if not np.isfinite(rows.rule_units).all():
        raise ForecastError("the planner's rule has no number for some rows")
    return rows
