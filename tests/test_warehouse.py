"""The warehouse beside what truly happened in the invented chain, and beside itself later."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime

import duckdb
import pytest
from support import Chain

from axdemand.errors import WarehouseError
from axdemand.simulator import judge

EARLIER, LAST = date(2026, 3, 23), date(2026, 3, 30)
SNAPSHOT_TABLES = ("demand_features", "demand_season", "promotion_plan")


# Beside the truth ------------------------------------------------------------------------------


def test_every_shipment_is_known_as_the_carrier_last_told_it(built: Chain) -> None:
    told = {
        (one.id, one.purchase_order, one.item_code, one.units, one.status, one.eta)
        for one in built.platform.carrier.shipments(datetime(2020, 1, 1, tzinfo=UTC))
    }
    known = built.rows(
        "select shipment_id, purchase_order, item_id, units, status, eta"
        " from stg_carrier__shipments"
    )
    assert len(known) == len(told) > 20
    assert set(known) == told


def test_a_day_is_listed_when_the_assortment_said_so(built: Chain) -> None:
    ((days, different),) = built.rows(
        """
        select count(*), count(*) filter (t.listed <> coalesce(s.is_listed, false))
        from truth as t
        left join fct_stock_daily as s
            on s.location_id = t.location_id and s.item_id = t.item_id and s.business_day = t.day
        where t.day <= (select max(business_day) from fct_stock_daily)
        """
    )
    assert (days > 5000, different) == (True, 0)


def test_restored_stock_is_what_there_was(built: Chain) -> None:
    """Papers may be posted some days late, so the last week is allowed a few that are missing."""
    settled, last_week = built.rows(judge.STOCK)
    assert settled[1:] == (5241, 0), "item-days older than a week, and how many of them are wrong"
    assert last_week[2] <= 0.02 * last_week[1]


def test_every_unit_is_sold_on_the_day_it_was_bought(built: Chain) -> None:
    ((units, different),) = built.rows(judge.SALES)
    assert units > 1000
    assert different == 0


def test_empty_shelves_are_found_unless_ax_counts_goods_that_are_gone(built: Chain) -> None:
    ((empty, found, on_paper_only, wrongly),) = built.rows(judge.EMPTY_SHELVES)
    assert wrongly == 0, "a day must not be called out of stock when something could be bought"
    assert found + on_paper_only == empty
    assert found > 0.8 * empty


def test_a_day_ends_with_what_it_began_with_and_what_moved(built: Chain) -> None:
    assert (
        built.rows(
            """
            select s.location_id, s.item_id, s.business_day
            from (
                select
                    *,
                    lag(closing_units) over series as closed_before,
                    lag(business_day) over series as day_before
                from fct_stock_daily
                window series as (partition by location_id, item_id order by business_day)
            ) as s
            left join (
                select location_id, item_id, stock_day, sum(units) as units
                from fct_stock_movement
                group by all
            ) as m
                on m.location_id = s.location_id and m.item_id = s.item_id
                and m.stock_day = s.business_day
            where
                s.opening_units + coalesce(m.units, 0) <> s.closing_units
                or (s.day_before = s.business_day - 1 and s.closed_before <> s.opening_units)
            """
        )
        == []
    )


# Beside itself ---------------------------------------------------------------------------------


@contextmanager
def side_by_side(one: Chain, other: Chain) -> Iterator[duckdb.DuckDBPyConnection]:
    """Both warehouses in one connection, as `one` and `other`."""
    with duckdb.connect() as connection:
        for name, chain in (("one", one), ("other", other)):
            path = chain.platform.warehouse.database
            connection.execute(f"attach '{path}' as {name} (read_only)")
        yield connection


def differences(one: Chain, other: Chain, table: str) -> tuple[int, int]:
    """Rows of the snapshots both chains have, and how many of them are not the same."""
    rows = f"""
        select * exclude (is_recorded) from {{}}.{table} where as_of in (
            select as_of from one.demand_features intersect select as_of from other.demand_features
        )
    """
    if table != "demand_features":
        rows = rows.replace("exclude (is_recorded)", "")
    a, b = rows.format("one"), rows.format("other")
    with side_by_side(one, other) as connection:
        found = connection.execute(
            f"""
            select
                (select count(*) from ({a})),
                (select count(*) from (({a}) except all ({b})))
                + (select count(*) from (({b}) except all ({a})))
            """
        ).fetchall()
    return found[0][0], found[0][1]


def test_a_snapshot_is_the_same_whenever_it_is_built(built: Chain, built_earlier: Chain) -> None:
    """Built a week earlier, without everything learnt since, the features are the same."""
    for table in SNAPSHOT_TABLES:
        rows, different = differences(built_earlier, built, table)
        assert (rows > 0, different) == (True, 0), table


def test_a_week_is_settled_from_the_night_that_knew_it_as_it_is_now(
    built: Chain, built_earlier: Chain
) -> None:
    """A backtest that stands on an earlier night is given the weeks settled by then. Were one of
    them different from what that night knew, it would look into the future."""
    settled = f"select * from other.demand_targets where settled_on <= '{EARLIER}'"
    with side_by_side(built_earlier, built) as connection:
        ((known, same, different),) = connection.execute(
            f"""
            select
                (select count(*) from one.demand_targets), (select count(*) from ({settled})),
                (select count(*) from ({settled} except select * from one.demand_targets))
            """
        ).fetchall()
    assert different == 0
    assert 0 < same < known, "and a week has changed since"


def test_the_newest_snapshot_is_what_the_facts_say_tonight(built: Chain) -> None:
    """The windows of the features worked out again, each on its own."""
    here = "where location_id = f.location_id and item_id = f.item_id"
    since = [f"business_day >= date '{LAST}' - {7 * weeks}" for weeks in (1, 4, 13, 52)]
    units = [f"(select sum(units_sold) from fct_sales_daily {here} and {day})" for day in since]
    days = [
        f"(select count(*) from fct_stock_daily {here} and {day}"
        " and is_listed and availability in ('in_stock', 'sold_out'))"
        for day in since
    ]
    found = built.rows(
        f"""
        select
            [nullif(units, 0) for units in [units_1w, units_4w, units_13w, units_52w]]
                is not distinct from [{", ".join(units)}],
            [available_days_1w, available_days_4w, available_days_13w, available_days_52w]
                = [{", ".join(days)}],
            stock_units = (
                select coalesce(sum(closing_units), 0) from fct_stock_daily
                {here} and business_day = date '{LAST}' - 1
            )
        from demand_features as f
        where as_of = '{LAST}'
        """
    )
    assert len(found) > 30
    assert set(found) == {(True, True, True)}


def test_the_season_of_a_category_is_the_sum_of_its_series(built: Chain) -> None:
    assert (
        built.rows(
            f"""
        (
            select category_id, week_start, category_units_sold, category_available_days
            from demand_season
            where as_of = '{LAST}'
        )
        except
        select
            category_id, cast(date_trunc('week', business_day) as date),
            sum(coalesce(units_sold, 0)),
            count(*) filter (availability in ('in_stock', 'sold_out'))
        from fct_stock_daily
        left join fct_sales_daily using (location_id, item_id, business_day)
        inner join dim_item using (item_id)
        where is_listed
        group by all
        """
        )
        == []
    )
    weeks = f"select count(distinct week_start) from demand_season where as_of = '{LAST}'"
    assert built.rows(weeks) == [(30,)]


def test_a_platform_that_starts_later_works_out_the_same_past(built: Chain, chain: Chain) -> None:
    """What is worked out from AX's own dates is what was recorded, for whoever was there."""
    world = chain.platform.world
    world.save_state(world.state().model_copy(update={"night": date(2026, 3, 30)}))
    chain.land()
    chain.build()
    recorded = "select count(*) from demand_features where is_recorded and as_of < '2026-03-30'"
    assert built.rows(recorded) == [(168,)]
    assert chain.rows(recorded) == [(0,)]
    for table in SNAPSHOT_TABLES:
        rows, different = differences(chain, built, table)
        assert (rows > 0, different) == (True, 0), table


def test_reading_while_the_warehouse_is_built_is_an_error_and_not_a_crash(chain: Chain) -> None:
    with (
        duckdb.connect(str(chain.platform.warehouse.database)),
        pytest.raises(WarehouseError, match="the warehouse cannot be read now"),
        chain.platform.warehouse.read(),
    ):
        pytest.fail("somebody writes to it")


def test_reading_a_warehouse_that_is_not_there_says_what_to_do(chain: Chain) -> None:
    with (
        pytest.raises(WarehouseError, match="build it first"),
        chain.platform.warehouse.read(),
    ):
        pytest.fail("there is nothing to read")
