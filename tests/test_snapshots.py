"""The warehouse beside itself on another night: what a night knew stays what it knew.

A snapshot that is published does not change. One that came out different would stop all others.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path

import duckdb
from support import EARLIER_NIGHT, LAST_NIGHT, Chain

from axdemand.contracts import ax_tables

SNAPSHOT_TABLES = ("demand_features", "demand_season", "promotion_plan")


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


def settled_weeks(earlier: Chain, later: Chain, night: date) -> tuple[int, int]:
    """The weeks that a later warehouse calls settled by this night, and how many of them the night
    itself knew otherwise. A backtest that stands on the night would look into the future there."""
    settled = f"select * from other.demand_targets where settled_on <= '{night}'"
    with side_by_side(earlier, later) as connection:
        found = connection.execute(
            f"""
            select
                (select count(*) from ({settled})),
                (select count(*) from ({settled} except select * from one.demand_targets))
            """
        ).fetchall()
    return found[0][0], found[0][1]


def test_a_snapshot_is_the_same_whenever_it_is_built(built: Chain, built_earlier: Chain) -> None:
    """Built two weeks earlier, without what was learnt since, the features are the same."""
    ((learnt,),) = built.rows(
        f"""
        select count(*)
        from fct_stock_movement
        where stock_day < '{EARLIER_NIGHT}' and first_known_on > '{EARLIER_NIGHT}'
        """
    )
    assert learnt > 0, "without a paper that came late this would prove nothing"
    for table in SNAPSHOT_TABLES:
        rows, different = differences(built_earlier, built, table)
        assert (rows > 0, different) == (True, 0), table


OFFICE = """
    -- Every offer is also for a product that nobody has made an item of.
    insert into j_RETAILGROUPMEMBERLINE by name
    select * replace (RECID + 1000 as RECID, 999 as PRODUCT) from j_RETAILGROUPMEMBERLINE;

    insert into j_RETAILPERIODICDISCOUNTLINE by name
    select * replace (
        RECID + 1000 as RECID, LINENUM + 1 as LINENUM,
        RETAILGROUPMEMBERLINE + 1000 as RETAILGROUPMEMBERLINE
    )
    from j_RETAILPERIODICDISCOUNTLINE;

    -- On 4 March it becomes one, a television gets another name and goes to another category, and
    -- an offer is cut short.
    insert into j_INVENTTABLE by name
    select * replace (
        date '2026-03-05' as night, 999 as RECID, 999 as PRODUCT, 'NEW-00099' as ITEMID
    )
    from j_INVENTTABLE where ITEMID = 'TVS-00014'
    union all by name
    select * replace (
        date '2026-03-05' as night, 'U' as op, RECVERSION + 1 as RECVERSION,
        'SCREEN 14' as NAMEALIAS, 'AUDIO' as ITEMBUYERGROUPID
    )
    from j_INVENTTABLE where ITEMID = 'TVS-00014';

    insert into j_RETAILPERIODICDISCOUNT by name
    select * replace (
        date '2026-03-05' as night, 'U' as op, RECVERSION + 1 as RECVERSION,
        VALIDFROM as VALIDTO
    )
    from j_RETAILPERIODICDISCOUNT where OFFERID = 'OFFER-000031';
"""


def test_what_the_office_changes_leaves_old_snapshots_as_they_were(
    chain: Chain, tmp_path: Path
) -> None:
    """What is published does not change, so one that came out different would stop all others."""
    with chain.platform.world.open_journal(to_change=True) as connection:
        connection.execute(OFFICE)
    chain.land()
    chain.build()
    before = chain.copy_to(tmp_path / "before")
    chain.land_until(date(2026, 3, 9))
    chain.build()
    changed = {table: differences(before, chain, table)[1] for table in SNAPSHOT_TABLES}
    assert changed == dict.fromkeys(SNAPSHOT_TABLES, 0)
    categories = "select as_of, category_id from demand_features where item_id = 'TVS-00014'"
    assert dict(chain.rows(f"{categories} and as_of >= '2026-03-02'")) == {
        date(2026, 3, 2): "TVS",
        date(2026, 3, 9): "AUDIO",
    }
    planned = "select distinct as_of from promotion_plan where item_id = 'NEW-00099'"
    assert chain.rows(planned) == [(date(2026, 3, 9),)]


# Who a store, a lot and a combination of dimensions are, and which statement an order came from, is
# written once. Such rows are only ever deleted.
WRITTEN_ONCE = {"INVENTDIM", "INVENTTRANSORIGIN", "RETAILCHANNELTABLE", "RETAILSALESTABLE"}
EMPTY = {"VARCHAR": "''", "TIMESTAMP": "timestamp '1900-01-01'"}


def shake(journal: duckdb.DuckDBPyConnection, table: str, night: date) -> int:
    """Change rows of a table in every way there is, and return how many: a few are deleted, a few
    are there twice, and in a few each column becomes empty or what another row has."""
    columns = {
        name: kind
        for name, kind, *_ in journal.execute(f"describe j_{table}").fetchall()
        if name not in {"night", "op", "moment", "RECID", "RECVERSION"}
    }
    ways = 1 if table in WRITTEN_ONCE else 2 + 2 * len(columns)
    values = ", ".join(
        f"case place % {ways} when {2 * way} then {EMPTY.get(kind, '0')}"
        f" when {2 * way + 1} then lag({name}) over (order by place) else {name} end as {name}"
        for way, (name, kind) in enumerate(columns.items(), start=1)
    )
    ((rows,),) = journal.execute(
        f"""
        insert into j_{table} by name
        select
            $night as night, $night - interval 6 hour as moment, RECVERSION + 1 as RECVERSION,
            case place % {ways} when 0 then 'D' when 1 then 'I' else 'U' end as op,
            case place % {ways} when 1 then -RECID else RECID end as RECID,
            {values}
        from (
            select
                *,
                row_number() over (order by hash(RECID)) as place,
                count(*) over () as rows_there
            from (
                select * from j_{table} where night < $night
                qualify
                    row_number() over (partition by RECID order by night desc, moment desc) = 1
                    and op <> 'D'
            )
        )
        where place <= least(4 * {ways}, rows_there // 2)
        """,
        {"night": night},
    ).fetchall()
    return int(rows)


def test_nothing_that_changes_in_ax_reaches_into_an_earlier_snapshot(
    chain: Chain, tmp_path: Path
) -> None:
    chain.land_until(date(2026, 3, 9))
    chain.build()
    before = chain.copy_to(tmp_path / "before")
    with chain.platform.world.open_journal(to_change=True) as journal:
        shaken = {table: shake(journal, table, date(2026, 3, 10)) for table in ax_tables()}
    assert all(shaken.values())
    chain.next_night()
    chain.build()
    changed = {table: differences(before, chain, table)[1] for table in SNAPSHOT_TABLES}
    assert changed == dict.fromkeys(SNAPSHOT_TABLES, 0)
    weeks, known_otherwise = settled_weeks(before, chain, date(2026, 3, 9))
    assert (weeks > 0, known_otherwise) == (True, 0)


def test_a_week_is_settled_from_the_night_that_knew_it_as_it_is_now(
    built: Chain, built_earlier: Chain
) -> None:
    ((known,),) = built_earlier.rows("select count(*) from demand_targets")
    weeks, known_otherwise = settled_weeks(built_earlier, built, EARLIER_NIGHT)
    assert known_otherwise == 0
    assert 0 < weeks < known, "and a week has changed since"


def test_the_newest_snapshot_is_what_the_facts_say_tonight(built: Chain) -> None:
    """The windows of the features worked out again, each on its own."""
    here = "where location_id = f.location_id and item_id = f.item_id"
    since = [f"business_day >= date '{LAST_NIGHT}' - {7 * weeks}" for weeks in (1, 4, 13, 52)]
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
                {here} and business_day = date '{LAST_NIGHT}' - 1
            )
        from demand_features as f
        where as_of = '{LAST_NIGHT}'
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
            where as_of = '{LAST_NIGHT}'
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
    weeks = f"select count(distinct week_start) from demand_season where as_of = '{LAST_NIGHT}'"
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
