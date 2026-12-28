"""The warehouse and the forecast beside what truly happened, which only an invented chain can tell.

No real installation can run this: that is why the chain keeps its own truth. The numbers in the
README come from here.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date

import duckdb
import numpy as np

from axdemand.datasets import PublishedDataset
from axdemand.ml.backtest import backtest_dates
from axdemand.ml.design import Rows, Tables, design, read_dataset
from axdemand.simulator.world import World
from axdemand.warehouse import Warehouse

# The truth has no row for a day on which an item was neither listed in a store nor there. Whatever
# the platform says of such a day is wrong, unless it is nothing. For the central warehouse there is
# no truth.
#
# Papers may be posted days after the goods moved, so the last week is judged on its own.
STOCK = """
    select
        day <= (select max(business_day) from fct_stock_daily) - 7 as is_settled,
        count(*) as days,
        count(*) filter (restored <> on_paper) as different
    from (
        select
            coalesce(t.day, s.business_day) as day,
            coalesce(t.book_close, 0) as on_paper,
            coalesce(s.closing_units, 0) as restored
        from truth as t
        full join (
            select * from fct_stock_daily where location_id in (select location_id from truth)
        ) as s
            on s.location_id = t.location_id and s.item_id = t.item_id and s.business_day = t.day
        where t.day is not null or s.closing_units <> 0
    )
    where day <= (select max(business_day) from fct_stock_daily)
    group by 1
    order by 1 desc
"""
SALES = """
    select
        sum(t.sold) as units,
        sum(abs(coalesce(s.units_sold, 0) - coalesce(t.sold, 0))) as different
    from truth as t
    full join fct_sales_daily as s
        on s.location_id = t.location_id and s.item_id = t.item_id and s.business_day = t.day
    where coalesce(t.day, s.business_day) <= (select max(business_day) from fct_stock_daily) - 7
"""
# AX counts goods that are gone until a count finds them missing, on the day of that count too.
EMPTY_SHELVES = """
    select
        count(*) filter (is_empty) as empty, count(*) filter (is_empty and is_found) as found,
        count(*) filter (is_empty and not is_found and was_on_paper) as on_paper_only,
        count(*) filter (is_found and not is_empty) as wrongly_found
    from (
        select
            coalesce(
                t.listed and t.shelf_open = 0 and t.shelf_close = 0 and t.sold = 0, false
            ) as is_empty,
            coalesce(s.is_listed and s.availability = 'out_of_stock', false) as is_found,
            t.book_close > 0 or exists (
                select 1
                from truth as before
                where
                    before.location_id = t.location_id and before.item_id = t.item_id
                    and before.day = t.day - 1
                    and before.shelf_close = 0 and before.book_close > 0
            ) as was_on_paper
        from truth as t
        full join fct_stock_daily as s
            on s.location_id = t.location_id and s.item_id = t.item_id and s.business_day = t.day
        where
            coalesce(t.day, s.business_day) <= (select max(business_day) from fct_stock_daily) - 7
    )
"""
MISSED = """
    select
        (select sum(estimated_missed_units) from fct_stockout) as estimated,
        (
            select sum(t.demand - t.sold)
            from truth as t
            inner join fct_stock_daily as s
                on
                    s.location_id = t.location_id and s.item_id = t.item_id
                    and s.business_day = t.day
            where t.listed and s.availability = 'out_of_stock'
        ) as truly
"""


def judge(warehouse: Warehouse, world: World, dataset: PublishedDataset) -> Iterator[str]:
    """What was found right and what was not, a line each."""
    with warehouse.read("fct_stock_daily", "fct_sales_daily", "fct_stockout") as connection:
        connection.register("truth", duckdb.read_parquet(str(world.truth), connection=connection))
        for is_settled, days, different in connection.execute(STOCK).fetchall():
            period = "older than a week" if is_settled else "of the last week"
            yield f"stock: {days - different:,} of {days:,} item-days {period} are right"
        units, different = connection.execute(SALES).fetchall()[0]
        yield f"sales: {different:,} of {units:,} units older than a week are on a wrong day"
        empty, found, on_paper, wrong = connection.execute(EMPTY_SHELVES).fetchall()[0]
        yield (
            f"empty shelves: {found:,} of {empty:,} item-days older than a week found,"
            f" {wrong:,} wrongly; on {on_paper:,} AX still counted goods that were gone"
        )
        estimated, truly = connection.execute(MISSED).fetchall()[0]
        yield f"missed sales on the days found: estimated {estimated:,.0f} units, truly {truly:,}"
    for name, with_marks, without in judge_marks(dataset, world):
        yield (
            f"rule against true demand, next 13 weeks, {name}: {with_marks} with the"
            f" out-of-stock marks; {without} without"
        )


# What the out-of-stock marks are worth ---------------------------------------------------------

# What the rule would read from a dataset made of sales and assortment without stock: every listed
# day counts as a day on which the item could be bought.
FEATURES_WITHOUT_MARKS = """
    select
        * replace (
            least(91, days_listed) as available_days_13w,
            least(364, days_listed) as available_days_52w,
            sum(least(364, days_listed)) over item as item_available_days_52w
        )
    from demand_features
    window item as (partition by as_of, item_id)
"""
SEASON_WITHOUT_MARKS = """
    with listed as (
        select f.category_id, t.week_start, sum(t.listed_days) as listed_days
        from demand_targets as t
        inner join (select distinct item_id, category_id from demand_features) as f using (item_id)
        group by all
    )
    select s.* replace (coalesce(l.listed_days, 0) as category_available_days)
    from demand_season as s
    left join listed as l using (category_id, week_start)
"""
TRUE_WEEKS = """
    select
        r.location_id, r.item_id, r.week_start, sum(t.demand) as demand,
        any_value(f.available_days_13w) < 0.9 * least(91, any_value(f.days_listed)) as was_short
    from design_rows as r
    inner join demand_features as f using (as_of, location_id, item_id)
    inner join truth as t
        on
            t.location_id = r.location_id and t.item_id = r.item_id and t.listed
            and t.day >= r.week_start and t.day < r.week_start + 7
    group by all
    having count(*) = 7
"""


@dataclass(frozen=True)
class Outcome:
    """Forecast against true demand."""

    wape: float
    bias: float

    def __str__(self) -> str:
        return f"error {self.wape:.3f}, bias {self.bias:+.1%}"


def judge_marks(dataset: PublishedDataset, world: World) -> Iterator[tuple[str, Outcome, Outcome]]:
    """The rule on the newest dataset, with the marks and without them, for two sets of series.

    Nothing when the chain is too young to look back.
    """
    published = dataset.dates()
    tables = read_dataset(dataset, published[-1]) if published else {}
    dates = backtest_dates(tables) if published else []
    if not dates:
        return
    without = _without_marks(tables)
    for name, only_short in (("all series", False), ("series that ran out before", True)):
        yield (
            name,
            _against_demand(tables, tables, dates, world, only_short=only_short),
            _against_demand(without, tables, dates, world, only_short=only_short),
        )


def _without_marks(tables: Tables) -> Tables:
    with duckdb.connect() as connection:
        for name, table in tables.items():
            connection.register(name, table)
        return {
            **tables,
            "demand_features": connection.sql(FEATURES_WITHOUT_MARKS).to_arrow_table(),
            "demand_season": connection.sql(SEASON_WITHOUT_MARKS).to_arrow_table(),
        }


def _against_demand(
    tables: Tables, truly: Tables, dates: list[date], world: World, *, only_short: bool
) -> Outcome:
    """The rule's forecast against what customers wanted, 4-week totals of each series.

    `truly` are the tables as published: they tell which series ran out before.
    """
    forecasts, demands, groups = [], [], []
    for number, day in enumerate(dates):
        rows = design(tables, [day], range(1, 14))
        with duckdb.connect() as connection:
            connection.register("design_rows", rows.table)
            connection.register("demand_features", truly["demand_features"])
            connection.register(
                "truth", duckdb.read_parquet(str(world.truth), connection=connection)
            )
            known = connection.sql(TRUE_WEEKS).to_arrow_table()
            connection.register("known", known)
            found = Rows(
                connection.sql(
                    """
                    select
                        r.rule_units, k.demand,
                        dense_rank() over (
                            order by location_id, item_id, (r.horizon_week - 1) // 4
                        ) as number
                    from design_rows as r
                    inner join known as k using (location_id, item_id, week_start)
                    where k.was_short or not $only_short
                    """,
                    params={"only_short": only_short},
                ).to_arrow_table()
            )
        forecasts.append(found.column("rule_units"))
        demands.append(found.column("demand"))
        groups.append(found.column("number") + number * 10_000_000)
    _, place = np.unique(np.concatenate(groups), return_inverse=True)
    forecast = np.bincount(place, weights=np.concatenate(forecasts))
    demand = np.bincount(place, weights=np.concatenate(demands))
    return Outcome(
        float(np.abs(forecast - demand).sum() / demand.sum()),
        float(forecast.sum() / demand.sum() - 1),
    )
