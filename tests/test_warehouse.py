"""The warehouse beside what truly happened in the invented chain."""

from datetime import UTC, datetime

import duckdb
import pytest
from support import Chain

from axdemand.errors import WarehouseError
from axdemand.simulator import judge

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
