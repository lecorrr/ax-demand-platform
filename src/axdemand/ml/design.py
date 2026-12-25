"""From the published tables to the rows a forecast works on."""

from collections.abc import Iterable, Sequence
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
FEATURES = (
    "promotion_days", "promotion_strength", "horizon_week", "list_price_uah", "season_index",
)  # fmt: skip

Tables = dict[str, pa.Table]


def read_dataset(dataset: PublishedDataset, as_of: date) -> Tables:
    """The published dataset of one date, each file checked against its manifest."""
    return {name: dataset.read(as_of, name) for name in TABLES}


def snapshots(tables: Tables) -> list[date]:
    """The dates there are features for, oldest first."""
    return sorted(tables["demand_features"]["as_of"].unique().to_pylist())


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

    def matrix(self, categories: Sequence[str]) -> Floats:
        """What the model sees: the features, and the category as its place in the given list."""
        places = {category: place for place, category in enumerate(categories)}
        category = [places.get(name, np.nan) for name in self.table["category_id"].to_pylist()]
        columns = [self.column(name) for name in FEATURES]
        return np.column_stack([*columns, np.asarray(category, dtype=np.float64)])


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


def with_outcomes(rows: Rows, targets: pa.Table, known_by: date | None = None) -> Rows:
    """The rows whose week is over and could be bought on at least one day, with what was sold.

    `known_by` takes only weeks that were settled on that night, for a backtest that lives then.
    """
    with duckdb.connect() as connection:
        connection.register("design_rows", rows.table)
        connection.register("demand_targets", targets)
        table = connection.sql(
            """
            select
                r.*, t.weekly_units_sold, t.available_days,
                t.weekly_units_sold / t.available_days * 7 as units_if_available
            from design_rows as r
            inner join demand_targets as t using (location_id, item_id, week_start)
            where
                t.listed_days = 7 and t.available_days > 0 and t.unreported_days = 0
                and ($known_by is null or t.settled_on <= $known_by)
            order by r.as_of, r.location_id, r.item_id, r.horizon_week
            """,
            params={"known_by": known_by},
        ).to_arrow_table()
    return Rows(table)
