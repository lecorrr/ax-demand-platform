"""How good the forecast would have been: trained as of past dates, compared with what came after.

Each date pretends to be today. The model sees only snapshots before it and weeks that were settled
by it. Forecasts are judged on the days the item could be bought, since the others say nothing about
demand.
"""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date

import duckdb
import numpy as np
import pyarrow as pa
from numpy.typing import NDArray

from axdemand.errors import ForecastError, TooLittleHistory
from axdemand.ml.design import Floats, Rows, Tables, design, snapshots, with_outcomes
from axdemand.ml.model import FEWEST_ROWS, PromotionModel, learned_uplift, with_uplift

MOST_DATES = 6
FEWEST_DATES = 3
WEEKS_BEHIND = 8
WEEKS_AHEAD = 4

MODEL, RULE = "rule and model", "planner's rule"
UPLIFT, LAST_YEAR, RECENT = "rule and one uplift", "same week last year", "last quarter's rate"
PROMOTIONS, NEXT_WEEKS = "weeks with a promotion", "weeks 1-13"


@dataclass(frozen=True)
class Score:
    """How one method did on one slice of a backtest."""

    method: str
    slice: str
    units: float
    # Error of 4-week totals per series, as a share of the units: single weeks are mostly chance.
    wape: float
    # Forecast units against actual ones: -0.05 is 5% too few.
    bias: float


@dataclass(frozen=True)
class Backtest:
    """The dates a model could be judged on, and every score."""

    dates: tuple[date, ...]
    scores: tuple[Score, ...]

    def score(self, method: str, name: str) -> Score:
        """How a method did on a slice."""
        for found in self.scores:
            if found.method == method and found.slice == name:
                return found
        raise ForecastError(f"the backtest has no {name!r} for {method!r}")

    @property
    def model_is_better(self) -> bool:
        """Whether the model beat everything simpler in the weeks it is there for."""
        slices = {score.slice for score in self.scores}
        if PROMOTIONS not in slices:
            return False
        others = {score.method for score in self.scores} - {MODEL}
        best = min(self.score(method, PROMOTIONS).wape for method in others)
        return self.score(MODEL, PROMOTIONS).wape < best


def backtest_dates(tables: Tables) -> list[date]:
    """Up to six dates of the last year with weeks to learn from and weeks to be judged by."""
    dates = snapshots(tables)
    weeks = tables["demand_targets"]["week_start"].to_pylist()
    if not dates or not weeks:
        return []
    last_week = max(weeks)
    usable = [
        day
        for day in dates
        # The first Monday of a month: after the first landing there is one every week, and near
        # neighbours would count the same promotions several times.
        if day.day <= 7
        and (day - dates[0]).days >= 7 * WEEKS_BEHIND
        and (last_week - day).days >= 7 * (WEEKS_AHEAD - 1)
    ][-12:]
    step = max(1, len(usable) // MOST_DATES)
    return usable[::-1][::step][:MOST_DATES][::-1]


def rows_known_on(tables: Tables, today: date) -> Rows:
    """The promotion weeks somebody could have trained on that morning."""
    before = [day for day in snapshots(tables) if day < today]
    if not before:
        raise TooLittleHistory(f"there is no snapshot before {today} to train on")
    promoted = design(tables, before, only_promoted=True)
    return with_outcomes(promoted, tables["demand_targets"], known_by=today)


def run_backtest(tables: Tables, dates: Sequence[date], *, seed: int, threads: int) -> Backtest:
    """Train as of every date, forecast from it, and compare with what was sold."""
    judged, parts, forecasts = [], [], []
    for today in dates:
        known = rows_known_on(tables, today)
        if len(known) < FEWEST_ROWS:
            continue  # nobody could have trained a model that morning
        judged.append(today)
        model = PromotionModel.train(known, seed=seed, threads=threads)
        rows = with_outcomes(design(tables, [today]), tables["demand_targets"])
        parts.append(rows.table)
        forecasts.append(
            {
                MODEL: model.forecast(rows),
                UPLIFT: with_uplift(rows, learned_uplift(known)),
                RULE: rows.rule_units,
                **_without_a_rule(rows, tables),
            }
        )
    if len(judged) < FEWEST_DATES:
        raise TooLittleHistory(
            f"a model can be judged on {len(judged)} past dates, {FEWEST_DATES} needed"
        )
    together = Rows(pa.concat_tables(parts))
    made = {method: np.concatenate([part[method] for part in forecasts]) for method in forecasts[0]}
    return Backtest(tuple(judged), tuple(_scores(together, made)))


def _without_a_rule(rows: Rows, tables: Tables) -> dict[str, Floats]:
    """What is used where nobody has a rule: last year's week, or the last quarter's average."""
    with duckdb.connect() as connection:
        connection.register("design_rows", rows.table)
        connection.register("demand_targets", tables["demand_targets"])
        connection.register("demand_features", tables["demand_features"])
        found = Rows(
            connection.sql(
                """
                select
                    coalesce(t.weekly_units_sold, 0) as last_year,
                    coalesce(f.units_13w / nullif(f.available_days_13w, 0) * 7, 0) as recent
                from design_rows as r
                inner join demand_features as f using (as_of, location_id, item_id)
                left join demand_targets as t
                    on
                        t.location_id = r.location_id and t.item_id = r.item_id
                        and t.week_start = r.week_start - 364 and t.settled_on <= r.as_of
                order by r.as_of, r.location_id, r.item_id, r.horizon_week
                """
            ).to_arrow_table()
        )
    return {LAST_YEAR: found.column("last_year"), RECENT: found.column("recent")}


def _scores(rows: Rows, forecasts: dict[str, Floats]) -> Iterator[Score]:
    # A week with four days on the shelf is compared with four sevenths of the forecast.
    share = rows.column("available_days") / 7
    sold = rows.column("weekly_units_sold")
    months = _four_weeks(rows)
    for name, chosen in slices(rows):
        for method, units in forecasts.items():
            if sold[chosen].sum() > 0:
                yield score(method, name, (units * share)[chosen], sold[chosen], months[chosen])


def _four_weeks(rows: Rows) -> NDArray[np.int64]:
    """A number for each snapshot, series and four weeks ahead."""
    with duckdb.connect() as connection:
        connection.register("design_rows", rows.table)
        found = connection.sql(
            """
            select
                dense_rank() over (
                    order by as_of, location_id, item_id, (horizon_week - 1) // 4
                ) - 1 as number
            from design_rows
            order by as_of, location_id, item_id, horizon_week
            """
        ).to_arrow_table()
    return np.asarray(found["number"].to_numpy(), dtype=np.int64)


def slices(rows: Rows) -> Iterator[tuple[str, NDArray[np.bool_]]]:
    """The parts a forecast is judged on: how far ahead, promotions, new items, each category."""
    weeks = rows.column("horizon_week")
    near = weeks <= 13
    yield PROMOTIONS, rows.is_promoted
    yield NEXT_WEEKS, near
    yield "weeks 1-4", weeks <= 4
    yield "weeks 5-13", near & (weeks > 4)
    yield "weeks 14-52", ~near
    yield "weeks 1-13, listed under 90 days", near & (rows.column("days_listed") < 90)
    categories = np.asarray(rows.table["category_id"].to_pylist(), dtype=np.str_)
    for category in np.unique(categories):
        yield f"weeks 1-13, {category}", near & (categories == category)


def score(
    method: str, name: str, forecast: Floats, actual: Floats, group: NDArray[np.int64]
) -> Score:
    """Compare the totals of each group."""
    _, place = np.unique(group, return_inverse=True)
    forecast_totals = np.bincount(place, weights=forecast)
    actual_totals = np.bincount(place, weights=actual)
    units = float(actual_totals.sum())
    return Score(
        method=method,
        slice=name,
        units=units,
        wape=float(np.abs(forecast_totals - actual_totals).sum() / units),
        bias=float(forecast_totals.sum() / units - 1),
    )
