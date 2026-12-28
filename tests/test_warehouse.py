"""The warehouse beside what truly happened in the invented chain."""

from datetime import UTC, date, datetime
from pathlib import Path

import duckdb
import pytest
from support import EARLIER_NIGHT, LAST_NIGHT, Chain

from axdemand.errors import WarehouseError
from axdemand.explain import explain_day
from axdemand.quality import Incidents
from axdemand.simulator import judge
from axdemand.warehouse import findings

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
    """The truth begins with the day a store opens: a listed day that it does not have is wrong."""
    ((days, different),) = built.rows(
        """
        select
            count(*) filter (t.listed),
            count(*) filter (coalesce(t.listed, false) <> coalesce(s.is_listed, false))
        from (select * from truth where day <= (select max(business_day) from fct_stock_daily)) as t
        full join fct_stock_daily as s
            on s.location_id = t.location_id and s.item_id = t.item_id and s.business_day = t.day
        """
    )
    assert (days > 3000, different) == (True, 0)


def test_a_day_a_store_was_closed_is_named_for_two_weeks(chain: Chain) -> None:
    """Nobody will ever tell of that day, so a warning that waited for it would never end."""
    closed = {"S001": date(2026, 2, 10), "S002": date(2026, 2, 24)}
    with chain.platform.world.open_journal(to_change=True) as journal:
        for store, day in closed.items():
            for table, column, place in (
                ("RETAILTRANSACTIONSALESTRANS", "TRANSDATE", "STORE"),
                ("RETAILSTATEMENTTABLE", "STATEMENTDATE", "STOREID"),
            ):
                journal.execute(
                    f"delete from j_{table} where {column} = ? and {place} = (select STORENUMBER"
                    " from j_RETAILCHANNELTABLE where INVENTLOCATION = ? limit 1)",
                    [day, store],
                )
    chain.land()
    (warning,) = (one for one in chain.build() if one.check == "stores_reported_yesterday")
    assert warning.sample == [{"location_id": "S002", "business_day": "2026-02-24"}]


def test_restored_stock_is_what_there_was(built: Chain) -> None:
    """Papers may be posted some days late, so the last week is allowed a few that are missing."""
    settled, last_week = built.rows(judge.STOCK)
    assert settled[1:] == (5413, 0), "item-days older than a week, and how many of them are wrong"
    assert last_week[2] <= 0.1 * last_week[1]


def test_every_unit_is_sold_on_the_day_it_was_bought(built: Chain) -> None:
    ((units, different),) = built.rows(judge.SALES)
    assert units > 1000
    assert different == 0


def test_empty_shelves_are_found_unless_ax_counts_goods_that_are_gone(built: Chain) -> None:
    ((empty, found, on_paper_only, wrongly),) = built.rows(judge.EMPTY_SHELVES)
    assert wrongly == 0, "a day must not be called out of stock when something could be bought"
    assert found + on_paper_only == empty
    assert found > 0.8 * empty


def test_what_never_was_is_called_wrong(built: Chain, tmp_path: Path) -> None:
    """The truth has no row for a day on which an item was neither listed in a store nor there."""
    never = built.rows(
        """
        select location_id, item_id
        from (select distinct location_id from truth), (select distinct item_id from truth)
        except
        select location_id, item_id from truth
        order by all
        """
    )[0]
    stock, sales, shelves = (
        built.rows(query)[0] for query in (judge.STOCK, judge.SALES, judge.EMPTY_SHELVES)
    )
    chain = built.copy_to(tmp_path / "data")
    with duckdb.connect(str(chain.platform.warehouse.database)) as connection:
        connection.execute(
            "insert into fct_sales_daily (location_id, item_id, business_day, units_sold)"
            " values (?, ?, '2026-03-07', 3)",
            never,
        )
        connection.execute(
            "insert into fct_stock_daily"
            " (location_id, item_id, business_day, is_listed, closing_units, availability)"
            " values ($1, $2, '2026-03-08', false, 5, 'in_stock'),"
            " ($1, $2, '2026-03-09', true, 0, 'out_of_stock'),"
            " ($1, $2, '2026-03-10', false, 0, 'sold_out')",
            never,
        )
    assert stock[2] == sales[1] == shelves[3] == 0
    assert chain.rows(judge.STOCK)[0] == (True, stock[1] + 1, 1), "the five units"
    assert chain.rows(judge.SALES)[0] == (sales[0], 3), "the three that were sold"
    assert chain.rows(judge.EMPTY_SHELVES)[0] == (*shelves[:3], 1), "the listed day"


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


# One day, explained ----------------------------------------------------------------------------


def test_a_day_is_explained_down_to_its_documents(built: Chain) -> None:
    ((location, item, day),) = built.rows(
        """
        select location_id, item_id, stock_day
        from fct_stock_movement
        where location_id <> 'DC01'
        group by all
        having count(distinct movement_type) > 1 and bool_or(movement_type = 'till sale')
        order by all
        limit 1
        """
    )
    first, opening, *moved, closing, last_night = explain_day(
        built.platform.warehouse, location.lower(), item, day
    )
    assert first.startswith(f"{item} in {location} on {day}: ")
    assert opening.endswith(" at opening")
    assert closing.endswith(" at closing")
    assert " last night, against " in last_night
    assert any("till sale ST-" in line for line in moved)
    units = [int(line.split()[0]) for line in [opening, *moved]]
    assert sum(units) == int(closing.split()[0])


def test_a_sale_that_ax_has_not_heard_of_is_said_to_be_one(chain: Chain) -> None:
    """Whoever compares the stock with AX on screen has to know about it."""
    # Saturday's statement of the second store is posted days later. Until then no receipt names it.
    chain.land_until(date(2026, 3, 8))
    chain.build()
    ((location, item, day, restored, ax, waiting),) = chain.rows(
        """
        select m.location_id, m.item_id, m.stock_day, b.restored_units, b.ax_units,
            b.units_not_posted
        from fct_stock_movement as m
        join int_stock_against_ax as b using (location_id, item_id)
        where m.movement_type = 'till sale' and m.document_id is null
        order by all
        limit 1
        """
    )
    assert (restored, waiting > 0) == (ax - waiting, True)
    lines = list(explain_day(chain.platform.warehouse, location, item, day))
    assert any("till sale" in line and line.endswith("; not in AX's ledger yet") for line in lines)
    assert (
        lines[-1].split()
        == (
            f"{restored} last night, against {ax} in AX, which has yet to take off {waiting} sold"
        ).split()
    )


def test_a_day_without_stock_says_what_it_cost(built: Chain) -> None:
    ((location, item, day),) = built.rows(
        """
        select location_id, item_id, first_day
        from fct_stockout
        where estimated_missed_units > 1
        order by all
        limit 1
        """
    )
    lines = list(explain_day(built.platform.warehouse, location, item, day))
    assert "out_of_stock" in lines[0]
    assert lines[-2].startswith(f"out of stock from {day} to ")
    assert "units were missed" in lines[-2]


def test_a_day_nobody_knows_anything_about_is_an_error(built: Chain) -> None:
    with pytest.raises(WarehouseError, match="nothing is known about TVS-99999 in S001"):
        list(explain_day(built.platform.warehouse, "S001", "TVS-99999", EARLIER_NIGHT))


def test_reading_while_the_warehouse_is_built_is_an_error_and_not_a_crash(chain: Chain) -> None:
    with (
        duckdb.connect(str(chain.platform.warehouse.database)),
        pytest.raises(WarehouseError, match="the warehouse cannot be read now"),
        chain.platform.warehouse.read(),
    ):
        pytest.fail("somebody writes to it")


def test_reading_a_warehouse_that_is_not_there_says_what_to_do(chain: Chain) -> None:
    with (
        pytest.raises(WarehouseError, match="run `axd night` first"),
        chain.platform.warehouse.read(),
    ):
        pytest.fail("there is nothing to read")


# What a dbt run says ---------------------------------------------------------------------------


def results(chain: Chain, **statuses: str) -> dict[str, object]:
    """A dbt run in which these nodes ended like this."""
    manifest = chain.platform.warehouse.manifest
    names = {
        node["name"]: key
        for part in ("nodes", "unit_tests")
        for key, node in manifest[part].items()
    }
    return {
        "results": [
            {
                "unique_id": names[name],
                "status": status,
                "failures": None,
                "message": "" if status in {"success", "pass"} else "Catalog Error: no such column",
            }
            for name, status in statuses.items()
        ]
    }


def test_a_model_that_builds_again_ends_the_incident_about_it(built: Chain, tmp_path: Path) -> None:
    book = Incidents(tmp_path / "incidents.db", "warehouse.duckdb")
    broken = findings(built.platform.warehouse, results(built, fct_stock_daily="error"))
    (incident,) = book.record(EARLIER_NIGHT, broken)
    assert (incident.check, incident.is_critical) == ("fct_stock_daily is built", True)
    works = findings(built.platform.warehouse, results(built, fct_stock_daily="success"))
    assert book.record(LAST_NIGHT, works) == []


def test_what_dbt_skipped_neither_opens_nor_ends_an_incident(built: Chain) -> None:
    skipped = results(built, fct_stock_daily="skipped", stock_is_not_negative="skipped")
    assert findings(built.platform.warehouse, skipped) == []


def test_the_order_in_which_dbt_finishes_changes_nothing(built: Chain) -> None:
    """Or the same trouble would give its incidents other numbers every time."""
    names = ["stock_is_not_negative", "fct_stock_daily", "fct_stockout"]
    there, back = (
        findings(built.platform.warehouse, results(built, **dict.fromkeys(order, "error")))
        for order in (names, names[::-1])
    )
    assert there == back


def test_a_unit_test_that_fails_is_critical_like_the_model_it_stops(built: Chain) -> None:
    """dbt skips the model and what hangs on it, so the tables there are yesterday's."""
    broken = results(built, a_stockout_is_one_row_per_unbroken_run="fail", fct_stockout="skipped")
    (finding,) = findings(built.platform.warehouse, broken)
    assert (finding.check, finding.is_critical, finding.passed) == (
        "a_stockout_is_one_row_per_unbroken_run",
        True,
        False,
    )


def test_a_warning_that_cannot_be_worked_out_is_critical(built: Chain) -> None:
    (finding,) = findings(built.platform.warehouse, results(built, stock_is_not_negative="error"))
    assert not finding.passed
    assert finding.is_critical, "nobody knows whether the stock is negative"
