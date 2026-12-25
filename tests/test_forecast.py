"""The planner's rule, by numbers one can check by hand."""

from collections.abc import Iterable, Sequence
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import numpy as np
import pyarrow as pa
import pytest
from hypothesis import given
from hypothesis import strategies as st

from axdemand.errors import ForecastError
from axdemand.ml.design import Tables, design

MONDAY = date(2026, 3, 2)
SERIES = {"location_id": "S1", "item_id": "A", "category_id": "TV"}
# One unit sold on each of 364 days, here and in every other store.
ONE_A_DAY = {
    "units_13w": 91, "available_days_13w": 91, "units_52w": 364, "available_days_52w": 364,
    "item_units_52w": 364, "item_available_days_52w": 364,
}  # fmt: skip


def series(**changes: Any) -> dict[str, Any]:
    """The features of one item in one store."""
    price = Decimal("100.00")
    return {**SERIES, "as_of": MONDAY, "days_listed": 364, "list_price_uah": price} | (
        ONE_A_DAY | changes
    )


def dataset(
    features: Sequence[dict[str, Any]],
    season: Sequence[tuple[int, int]] = ((7, 7),) * 52,
    promotions: Iterable[tuple[int, int, int]] = (),
) -> Tables:
    """Small tables: `season` is units and days of each of the last 52 weeks, a promotion is weeks
    ahead, days and percent."""
    return {
        "demand_features": pa.Table.from_pylist(list(features)),
        "demand_season": pa.Table.from_pylist(
            [
                {
                    "as_of": MONDAY,
                    "category_id": "TV",
                    "week_start": MONDAY + timedelta(weeks=week - 52),
                    "category_units_sold": units,
                    "category_available_days": days,
                }
                for week, (units, days) in enumerate(season)
            ]
        ),
        "promotion_plan": pa.Table.from_pylist(
            [
                {
                    "as_of": MONDAY,
                    "item_id": "A",
                    "week_start": MONDAY + timedelta(weeks=ahead - 1),
                    "promotion_days": days,
                    "planned_discount_percent": Decimal(percent),
                }
                for ahead, days, percent in promotions
            ],
            schema=pa.schema(
                {
                    "as_of": pa.date32(),
                    "item_id": pa.string(),
                    "week_start": pa.date32(),
                    "promotion_days": pa.int64(),
                    "planned_discount_percent": pa.decimal128(18, 2),
                }
            ),
        ),
    }


def rule(tables: Tables, *weeks: int, item: str = "A") -> list[float]:
    """What the rule says for some weeks ahead of item A."""
    rows = design(tables, [MONDAY], weeks)
    chosen = np.asarray([name == item for name in rows.table["item_id"].to_pylist()])
    return [round(units, 4) for units in rows.where(chosen).rule_units.tolist()]


# The planner's rule ----------------------------------------------------------------------------


def test_an_item_that_sells_one_a_day_is_expected_to_sell_seven_a_week() -> None:
    assert rule(dataset([series()]), 1, 8, 9, 52) == [7, 7, 7, 7]


def test_days_on_which_it_could_not_be_bought_do_not_lower_the_forecast() -> None:
    """Out of stock for the last half year, and one a day before that: still one a day."""
    half = {"units_52w": 182, "available_days_52w": 182}
    half |= {"item_units_52w": 182, "item_available_days_52w": 182}
    assert rule(dataset([series(units_13w=0, available_days_13w=0, **half)]), 1, 30) == [7, 7]


def test_the_last_quarter_counts_more_for_the_near_weeks() -> None:
    """Two a day lately, one a day over the year. Ten days at the yearly level are mixed in."""
    lately = (182 + 10) / (91 + 10)
    near, far = rule(dataset([series(units_13w=182)]), 8, 9)
    assert near == pytest.approx(7 * lately**0.7, abs=0.0001)
    assert far == pytest.approx(7 * lately**0.4, abs=0.0001)


def test_a_week_that_sold_twice_as_much_last_year_is_expected_to_do_so_again() -> None:
    season = [(7, 7)] * 52
    season[1] = (14, 7)
    first, second, third = rule(dataset([series()], season), 1, 2, 3)
    assert first == third
    assert second == pytest.approx(2 * first, abs=0.001)


@pytest.mark.parametrize(
    ("category_units", "store_days", "expected"),
    [
        # Nobody has had it on a shelf yet: one a day or three a day, like the others of its kind.
        (7, 0, 7.0),
        (21, 0, 21.0),
        # Two weeks in ten stores and none sold. The average of the category counts as one unit.
        (7, 140, 7 / 141),
    ],
)
def test_an_item_nobody_has_sold_yet_is_expected_to_sell_like_its_category(
    category_units: int, store_days: int, expected: float
) -> None:
    new = {
        "units_13w": 0, "available_days_13w": 0, "units_52w": 0, "available_days_52w": 0,
        "item_units_52w": 0, "item_available_days_52w": store_days, "days_listed": 0,
    }  # fmt: skip
    tables = dataset([series(**new)], season=[(category_units, 7)] * 52)
    assert rule(tables, 1, 30) == pytest.approx([expected] * 2, abs=0.0001)


@pytest.mark.parametrize(("sold_by_the_other", "expected"), [(364, 7.0), (182, 3.5)])
def test_an_item_new_to_a_store_sells_as_elsewhere_in_the_measure_of_the_store(
    sold_by_the_other: int, expected: float
) -> None:
    """What the store's other item says about the store: average, or half of it."""
    nothing_yet = {
        "units_13w": 0, "available_days_13w": 0, "units_52w": 0, "available_days_52w": 0,
    }  # fmt: skip
    other = series(item_id="B", units_52w=sold_by_the_other)
    tables = dataset([series(days_listed=0, **nothing_yet), other])
    assert rule(tables, 1, 52) == [expected, expected]


amounts = st.integers(0, 5000)
part_of_a_quarter = st.integers(0, 91)


@given(
    lately=st.tuples(amounts, part_of_a_quarter),
    before=st.tuples(amounts, st.integers(0, 273)),
    elsewhere=st.tuples(amounts, st.integers(0, 36_400)),
    season=st.lists(st.tuples(amounts, st.integers(0, 700)), min_size=1, max_size=52),
)
def test_the_rule_always_has_a_number(
    lately: tuple[int, int],
    before: tuple[int, int],
    elsewhere: tuple[int, int],
    season: list[tuple[int, int]],
) -> None:
    """Also with nothing sold, never on the shelf, or a category that is out of season."""
    features = series(
        units_13w=lately[0],
        available_days_13w=lately[1],
        units_52w=lately[0] + before[0],
        available_days_52w=lately[1] + before[1],
        item_units_52w=lately[0] + before[0] + elsewhere[0],
        item_available_days_52w=lately[1] + before[1] + elsewhere[1],
    )
    units = design(dataset([features], season), [MONDAY], (1, 26, 52)).rule_units
    assert (np.isfinite(units) & (units > 0)).all()


# The rows a forecast works on ------------------------------------------------------------------


def test_weeks_ahead_start_with_the_monday_of_the_snapshot() -> None:
    rows = design(dataset([series()]), [MONDAY], (1, 2, 52)).table
    assert rows["week_start"].to_pylist() == [MONDAY, date(2026, 3, 9), date(2027, 2, 22)]


def test_a_promotion_is_as_strong_as_its_discount_and_its_days() -> None:
    tables = dataset([series()], promotions=[(1, 7, 20), (3, 3, 20)])
    rows = design(tables, [MONDAY], (1, 2, 3))
    assert rows.column("promotion_strength").tolist() == pytest.approx([1.4, 0, 0.6])
    assert rows.is_promoted.tolist() == [True, False, True]
    assert design(tables, [MONDAY], (1, 2, 3), only_promoted=True).table.equals(
        rows.where(rows.is_promoted).table
    )


@pytest.mark.parametrize(
    ("dates", "weeks"), [([], [1]), ([MONDAY], []), ([MONDAY], [0]), ([MONDAY], [53])]
)
def test_no_date_or_a_week_beyond_the_year_is_refused(dates: list[date], weeks: list[int]) -> None:
    with pytest.raises(ForecastError, match="needs snapshots, and weeks ahead from 1 to 52"):
        design(dataset([series()]), dates, weeks)
