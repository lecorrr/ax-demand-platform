"""The planner's rule by numbers one can check by hand, and the model on a known answer."""

from collections.abc import Iterable, Sequence
from datetime import date, timedelta
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pytest
from hypothesis import given
from hypothesis import strategies as st
from known_answer import LAST_SNAPSHOT, tables_with, with_another_future

from axdemand.errors import ForecastError, TooLittleHistory
from axdemand.ml.backtest import (
    MODEL,
    PROMOTIONS,
    RULE,
    Backtest,
    Score,
    backtest_dates,
    rows_known_on,
    run_backtest,
    score,
)
from axdemand.ml.design import Rows, Tables, design, with_outcomes
from axdemand.ml.model import PromotionModel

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


@pytest.mark.parametrize(("sold_that_day", "expected"), [(0, 0.7), (3, 21.0), (40, 35.0)])
def test_the_first_day_of_a_store_does_not_decide_its_year(
    sold_that_day: int, expected: float
) -> None:
    """Nothing sold, or the crowd of an opening: a store is a tenth to five times the average."""
    one_day = {"units_13w": sold_that_day, "available_days_13w": 1, "days_listed": 1}
    other = series(item_id="B", units_52w=sold_that_day, available_days_52w=1, **one_day)
    not_there_yet = {
        "units_13w": 0, "available_days_13w": 0, "units_52w": 0, "available_days_52w": 0,
    }  # fmt: skip
    tables = dataset([series(days_listed=1, **not_there_yet), other])
    assert rule(tables, 1, 52) == pytest.approx([expected] * 2)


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


def outcome(week: int, **changes: Any) -> dict[str, Any]:
    known = {"listed_days": 7, "available_days": 7, "unreported_days": 0, "weekly_units_sold": 5}
    start = MONDAY + timedelta(weeks=week - 1)
    place = {"location_id": "S1", "item_id": "A", "week_start": start}
    return {**place, **known, "settled_on": start + timedelta(days=7)} | changes


def test_a_week_counts_by_the_days_on_which_the_item_could_be_bought() -> None:
    targets = pa.Table.from_pylist(
        [
            outcome(1),
            outcome(2, available_days=3, weekly_units_sold=3),
            outcome(3, available_days=0, weekly_units_sold=0),
            outcome(4, unreported_days=1),
            outcome(5, listed_days=6),
            outcome(6, settled_on=date(2026, 5, 1)),
        ]
    )
    rows = design(dataset([series()]), [MONDAY], range(1, 9))
    found = with_outcomes(rows, targets)
    assert found.column("horizon_week").tolist() == [1, 2, 6]
    assert found.column("units_if_available").tolist() == [5, 7, 5]
    known = with_outcomes(rows, targets, known_by=date(2026, 4, 30))
    assert known.column("horizon_week").tolist() == [1, 2], "week 6 was settled on May 1"


# Judging a forecast ----------------------------------------------------------------------------


def test_error_and_bias_are_of_four_week_totals() -> None:
    """Too much in one week and too little in the next is no error; over two months it is."""
    forecast, actual = np.array([4.0, 0.0, 6.0, 0.0]), np.array([0.0, 4.0, 2.0, 2.0])
    together = score("m", "s", forecast, actual, np.array([0, 0, 1, 1]))
    assert (together.units, together.wape, together.bias) == (8, 0.25, 0.25)
    apart = score("m", "s", forecast, actual, np.array([0, 1, 2, 3]))
    assert (apart.wape, apart.bias) == (1.75, 0.25)


@pytest.mark.parametrize(("model", "is_better"), [(0.39, True), (0.40, False), (0.41, False)])
def test_a_model_is_used_only_when_it_beats_everything_simpler(
    model: float, *, is_better: bool
) -> None:
    def backtest(name: str) -> Backtest:
        scores = (
            Score(MODEL, name, 100, model, 0),
            Score(RULE, name, 100, 0.47, 0),
            Score("one more", name, 100, 0.40, 0),
        )
        return Backtest((MONDAY,), scores)

    assert backtest(PROMOTIONS).model_is_better is is_better
    assert not backtest("weeks 1-13").model_is_better, "a model for promotions, without any"


# The model on a known answer -------------------------------------------------------------------


@pytest.fixture(scope="module")
def doubled() -> Tables:
    return tables_with(uplift=1.0)


@pytest.fixture(scope="module")
def known(doubled: Tables) -> Rows:
    return rows_known_on(doubled, LAST_SNAPSHOT)


@pytest.fixture(scope="module")
def model(known: Rows) -> PromotionModel:
    return PromotionModel.train(known, seed=1, threads=1)


def test_the_model_learns_what_a_promotion_adds(doubled: Tables) -> None:
    result = run_backtest(doubled, backtest_dates(doubled), seed=1, threads=1)
    assert result.model_is_better
    assert result.score(RULE, PROMOTIONS).bias < -0.35, "the rule does not know of promotions"
    learnt = result.score(MODEL, PROMOTIONS)
    assert learnt.wape < 0.05
    assert abs(learnt.bias) < 0.02


def test_where_promotions_add_nothing_no_model_is_used() -> None:
    tables = tables_with(uplift=0.0)
    assert not run_backtest(tables, backtest_dates(tables), seed=1, threads=1).model_is_better


def test_a_backtest_sees_nothing_of_what_came_later(doubled: Tables) -> None:
    """With a hundred times the sales afterwards, every method would have said the same."""
    dates = backtest_dates(doubled)[-3:]

    def said(tables: Tables) -> dict[tuple[str, str], float]:
        scores = run_backtest(tables, dates, seed=1, threads=1).scores
        return {(one.method, one.slice): one.units * (1 + one.bias) for one in scores}

    unchanged = said(doubled)
    today = dates[-1]
    changed = with_another_future(doubled, today)
    assert rows_known_on(changed, today).table.equals(rows_known_on(doubled, today).table)
    assert design(changed, [today]).table.equals(design(doubled, [today]).table)
    assert said(changed) == pytest.approx(unchanged)


def test_backtest_dates_are_months_apart_with_weeks_on_both_sides(doubled: Tables) -> None:
    dates = backtest_dates(doubled)
    assert dates == sorted(set(dates))
    assert len(dates) == 6
    assert all((late - early).days >= 28 for early, late in pairwise(dates))
    assert dates[0] >= date(2025, 1, 6) + timedelta(weeks=8)
    last_week = max(doubled["demand_targets"]["week_start"].to_pylist())
    assert dates[-1] <= last_week - timedelta(weeks=3)


def test_a_date_on_which_nobody_could_have_trained_is_left_out(doubled: Tables) -> None:
    dates = backtest_dates(doubled)
    assert run_backtest(doubled, dates, seed=1, threads=1).dates == tuple(dates[1:])
    with pytest.raises(TooLittleHistory, match="can be judged on 2 past dates, 3 needed"):
        run_backtest(doubled, dates[:3], seed=1, threads=1)


def test_weeks_without_a_promotion_are_the_rule(doubled: Tables, model: PromotionModel) -> None:
    rows = design(doubled, [LAST_SNAPSHOT])
    units, promoted = model.forecast(rows), rows.is_promoted
    assert promoted.any()
    assert np.array_equal(units[~promoted], rows.rule_units[~promoted])
    assert (units[promoted] > 1.3 * rows.rule_units[promoted]).all()


def test_a_new_category_gets_a_number_as_well(model: PromotionModel) -> None:
    tables = dataset([series()], promotions=[(1, 7, 20)])
    units = model.forecast(design(tables, [MONDAY], [1]))
    assert np.isfinite(units).all()


def test_training_can_be_repeated(known: Rows, model: PromotionModel) -> None:
    again = PromotionModel.train(known, seed=1, threads=1)
    assert again.booster.model_to_string() == model.booster.model_to_string()
    other = PromotionModel.train(known, seed=2, threads=1)
    assert other.booster.model_to_string() != model.booster.model_to_string()


def test_the_same_training_gives_the_same_files_on_a_larger_machine(
    known: Rows, model: PromotionModel, tmp_path: Path
) -> None:
    """The registry knows a repeated training by them. More threads must not make a new version."""
    model.save(tmp_path / "one")
    PromotionModel.train(known, seed=1, threads=2).save(tmp_path / "two")
    for path in (tmp_path / "one").iterdir():
        assert path.read_bytes() == (tmp_path / "two" / path.name).read_bytes()


def test_too_few_promotions_teach_nothing(known: Rows) -> None:
    few = Rows(known.table.slice(0, 499))
    with pytest.raises(TooLittleHistory, match="499 promotion weeks are too few"):
        PromotionModel.train(few, seed=1, threads=1)


def test_a_saved_model_forecasts_the_same(
    doubled: Tables, model: PromotionModel, tmp_path: Path
) -> None:
    model.save(tmp_path)
    assert {path.name for path in tmp_path.iterdir()} == {"model.txt", "model.json"}
    rows = design(doubled, [LAST_SNAPSHOT])
    loaded = PromotionModel.load(tmp_path)
    assert np.array_equal(loaded.forecast(rows), model.forecast(rows))
    assert loaded.importance() == model.importance()


@pytest.mark.parametrize(
    ("file", "text", "message"),
    [
        ("model.txt", "tree", "not a saved model"),
        ("model.json", "{}", "not a saved model"),
        ("model.json", '{"features": ["price"], "categories": []}', "trained on other features"),
    ],
)
def test_a_model_this_code_cannot_use_is_refused(
    model: PromotionModel, tmp_path: Path, file: str, text: str, message: str
) -> None:
    model.save(tmp_path)
    (tmp_path / file).write_text(text)
    with pytest.raises(ForecastError, match=message):
        PromotionModel.load(tmp_path)


def test_a_model_that_is_not_there_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ForecastError, match="not a saved model"):
        PromotionModel.load(tmp_path / "nowhere")
