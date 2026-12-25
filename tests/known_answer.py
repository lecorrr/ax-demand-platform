"""A published dataset in which the effect of a promotion is known, because it was put there.

Sixty series sell the same number every week. In a promotion they sell `uplift` times that more for
each unit of promotion strength, where 20% off for a whole week is 1.4.
"""

from datetime import date

import duckdb
import pyarrow as pa
import pyarrow.compute as pc

from axdemand.ml.design import TABLES, Tables

FIRST_WEEK = date(2024, 1, 1)
WEEKS = 122
LAST_SNAPSHOT = date(2026, 5, 4)


def tables_with(uplift: float) -> Tables:
    """Two years and four months of sales, and a snapshot on the first Monday of a month."""
    with duckdb.connect() as connection:
        connection.execute(
            f"""
            create table series as
            select
                's' || s as location_id, 'i' || i as item_id, 'c' || (i % 3) as category_id,
                i, 10 * (1 + i % 4) * (1 + s % 2) as usual_units
            from range(5) as s(s), range(12) as i(i);

            create table weeks as
            select w, date '{FIRST_WEEK}' + cast(7 * w as integer) as week_start
            from range({WEEKS} + 52) as w(w);

            -- Every item each eleven weeks, so not in the same week as last year, at 10, 20 or 30
            -- percent off.
            create table promotions as
            select 'i' || i as item_id, week_start, 7 as promotion_days, 10 * (1 + i % 3) as percent
            from range(12) as i(i), weeks
            where (w + 5 * i) % 11 = 0;

            create table demand_targets as
            select
                location_id, item_id, week_start, 7 as listed_days, 7 as available_days,
                0 as unreported_days, week_start + 7 as settled_on,
                cast(round(usual_units * (1 + {uplift} * 7 * coalesce(percent, 0) / 100)) as bigint)
                    as weekly_units_sold
            from series cross join weeks left join promotions using (item_id, week_start)
            where w < {WEEKS};

            create table snapshots as
            select week_start as as_of from weeks
            where w between 52 and {WEEKS} and day(week_start) <= 7;

            create table sold as
            select as_of, series.*, week_start, weekly_units_sold as units
            from snapshots, demand_targets join series using (location_id, item_id)
            where week_start >= as_of - 364 and week_start < as_of;

            create table demand_features as
            select
                as_of, location_id, item_id, category_id, 400 as days_listed,
                sum(units) filter (week_start >= as_of - 91) as units_13w, 91 as available_days_13w,
                sum(units) as units_52w, 364 as available_days_52w,
                sum(sum(units)) over item as item_units_52w, 5 * 364 as item_available_days_52w,
                cast(100 * (1 + i) as decimal(18, 2)) as list_price_uah
            from sold
            group by as_of, location_id, item_id, category_id, i
            window item as (partition by as_of, item_id);

            create table demand_season as
            select
                as_of, category_id, week_start, sum(units) as category_units_sold,
                7 * count(*) as category_available_days
            from sold group by all;

            create table promotion_plan as
            select
                as_of, item_id, week_start, promotion_days,
                cast(percent as decimal(18, 2)) as planned_discount_percent
            from snapshots, promotions
            where week_start >= as_of and week_start < as_of + 364;
            """
        )
        return {name: _table(connection, name) for name in TABLES}


def _table(connection: duckdb.DuckDBPyConnection, name: str) -> pa.Table:
    return connection.sql(f"select * from {name} order by all").to_arrow_table()


def as_known_on(tables: Tables, today: date) -> Tables:
    """Only what had been learnt by this morning."""
    return {
        name: table.filter(pc.field(_learnt(name)) <= pa.scalar(today))
        for name, table in tables.items()
    }


def _learnt(name: str) -> str:
    return "settled_on" if name == "demand_targets" else "as_of"


def with_another_future(tables: Tables, today: date) -> Tables:
    """The same up to this morning. What was learnt later is a hundred times as large."""
    changes = {
        "demand_features": "units_52w",
        "demand_season": "category_units_sold",
        "promotion_plan": "promotion_days",
        "demand_targets": "weekly_units_sold",
    }
    with duckdb.connect() as connection:
        for name, table in tables.items():
            connection.register(f"given_{name}", table)
            connection.execute(
                f"""
                create table {name} as
                select * replace (
                    if({_learnt(name)} > date '{today}', 100, 1) * {changes[name]}
                        as {changes[name]}
                )
                from given_{name}
                """
            )
        return {name: _table(connection, name) for name in tables}
