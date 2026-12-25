"""The invented chain: the same for the same seed, and its AX agrees with itself."""

from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from known_answer import LAST_SNAPSHOT, tables_with
from support import SEED, Chain, digests

from axdemand.datasets import Provenance, PublishedDataset
from axdemand.errors import SimulationError
from axdemand.nights import landing_moment
from axdemand.simulator.ax_rows import require_fitting
from axdemand.simulator.chain import Size
from axdemand.simulator.faults import begin_next_night
from axdemand.simulator.judge import judge_marks
from axdemand.simulator.world import World, build_world

MONDAY = date(2026, 3, 2)


def test_the_same_seed_makes_the_same_chain(tiny_world: World, tmp_path: Path) -> None:
    again = digests(build_world(tmp_path / "again", "tiny", SEED))
    assert len(again) > 20
    assert again == digests(tiny_world)
    other = digests(build_world(tmp_path / "other", "tiny", SEED + 1))
    assert other["truth"] != again["truth"]


def test_nobody_buys_what_is_not_there(tiny_world: World) -> None:
    with duckdb.connect() as connection:
        connection.register("truth", connection.read_parquet(str(tiny_world.truth)))
        wrong = """
            select * from truth
            where shelf_open < 0 or shelf_close < 0 or book_close < 0
                or sold < 0 or sold > demand or shelf_close > book_close
        """
        assert connection.execute(wrong).fetchall() == []
        lost = connection.execute("select sum(demand - sold) from truth").fetchall()
    assert lost[0][0] > 100, "without lost sales there would be nothing to find"


def test_the_balance_of_the_invented_ax_is_the_sum_of_its_ledger(tiny_world: World) -> None:
    """As in the real one, on every night: what a check compares must be right to begin with."""
    nights = (MONDAY, date(2026, 3, 15), date(2026, 3, 30))
    query = """
        with ledger as (
            select ITEMID, INVENTDIMID, QTY, STATUSISSUE, STATUSRECEIPT, op
            from j_INVENTTRANS where night <= $night
            qualify row_number() over (partition by RECID order by night desc, moment desc) = 1
        ),
        balance as (
            select ITEMID, INVENTDIMID, PHYSICALINVENT, op
            from j_INVENTSUM where night <= $night
            qualify row_number() over (partition by RECID order by night desc, moment desc) = 1
        )
        select count(*), count(*) filter (coalesce(b.units, 0) <> coalesce(l.units, 0))
        from (
            select ITEMID, INVENTDIMID, sum(PHYSICALINVENT) as units
            from balance where op <> 'D' group by all
        ) as b
        full join (
            select ITEMID, INVENTDIMID, sum(QTY) as units
            from ledger
            where op <> 'D' and (STATUSISSUE in (1, 2, 3) or STATUSRECEIPT in (1, 2, 3))
            group by all
        ) as l using (ITEMID, INVENTDIMID)
    """
    with tiny_world.open_journal() as connection:
        for night in nights:
            ((places, different),) = connection.execute(query, {"night": night}).fetchall()
            assert (places > 50, different) == (True, 0), night


# What a chain can be ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("size", "message"),
    [
        ((3, 9, MONDAY, MONDAY, MONDAY), "a chain opens, then the platform goes live"),
        ((3, 9, date(2026, 1, 1), date(2026, 3, 3), date(2026, 4, 1)), "goes live on a Monday"),
        ((2, 9, date(2026, 1, 1), MONDAY, MONDAY), "needs at least 3 stores and 9 items"),
        ((3, 8, date(2026, 1, 1), MONDAY, MONDAY), "needs at least 3 stores and 9 items"),
    ],
)
def test_a_chain_that_makes_no_sense_is_refused(size: Sequence[Any], message: str) -> None:
    with pytest.raises(SimulationError, match=message):
        Size(*size)


def test_its_nights_end(tiny_world: World, tmp_path: Path) -> None:
    folder = tmp_path / "sim"
    folder.mkdir()
    world = World(folder)
    world.save_state(tiny_world.state().model_copy(update={"night": date(2026, 3, 30)}))
    with pytest.raises(SimulationError, match="the invented chain ends on 2026-03-30"):
        begin_next_night(world)


def test_a_statement_that_is_posted_twice_is_reversed_line_by_line(chain: Chain) -> None:
    """Also the return among its lines: goods that leave are an issue, goods that come a receipt."""
    world = chain.platform.world
    while world.state().night < date(2026, 3, 10):
        begin_next_night(world)
    assert begin_next_night(world, "double-posting") == (
        "SO-ST-S001-260310 is posted twice: 3 lines, 3 units, reversed in two nights"
    )
    with world.open_journal() as journal:
        without_a_status = """
            select RECID, QTY, STATUSISSUE, STATUSRECEIPT from j_INVENTTRANS
            where (QTY < 0) <> (STATUSISSUE > 0) or (QTY > 0) <> (STATUSRECEIPT > 0)
        """
        assert journal.execute(without_a_status).fetchall() == []
        by_night = """
            select t.night, list(t.QTY::int order by t.QTY) from j_INVENTTRANS as t
            inner join j_INVENTTRANSORIGIN as o on o.RECID = t.INVENTTRANSORIGIN
            where o.REFERENCEID = 'SO-ST-S001-260310' and t.op = 'I'
            group by t.night order by t.night
        """
        assert journal.execute(by_night).fetchall() == [
            (date(2026, 3, 11), [-2, -2, -2, -2, 1, 1]),
            (date(2026, 3, 13), [-1, 2, 2]),
        ]


def test_a_text_that_does_not_fit_into_ax_is_refused(chain: Chain) -> None:
    """The replay would show it, and SQL Server never can."""
    with chain.platform.world.open_journal(to_change=True) as journal:
        journal.execute("update j_INVENTLOCATION set INVENTLOCATIONID = 'WAREHOUSE-1'")
        with pytest.raises(
            SimulationError, match=r"INVENTLOCATION\.INVENTLOCATIONID holds 10 char"
        ):
            require_fitting(journal)
        require_fitting(journal, MONDAY)


def test_a_folder_without_a_chain_says_what_to_do(tmp_path: Path) -> None:
    with pytest.raises(SimulationError, match="run `axd sim build`"):
        World(tmp_path).state()
    (tmp_path / "world.json").write_text('{"size": "tiny"}')
    with pytest.raises(SimulationError, match="not a saved chain"):
        World(tmp_path).open_journal()
    with pytest.raises(SimulationError, match="no size 'huge': choose from tiny, demo, large"):
        build_world(tmp_path, "huge", SEED)


# What the out-of-stock marks are worth ---------------------------------------------------------


def test_a_shelf_that_was_empty_half_the_time_halves_a_forecast_without_marks(
    tmp_path: Path,
) -> None:
    """Customers want the same every day. Half of the days there was nothing to buy."""
    tables = tables_with(uplift=0.0)
    with duckdb.connect() as connection:
        for name, table in tables.items():
            connection.register(name, table)
        halved = ", ".join(
            f"{name} / 2.0 as {name}"
            for name in tables["demand_features"].column_names
            if name.startswith(("units_", "available_days_", "item_units_", "item_available_"))
        )
        features: pa.Table = connection.sql(
            f"select * replace ({halved}) from demand_features"
        ).to_arrow_table()
        truth = connection.sql(
            """
            select
                location_id, item_id, week_start + cast(d as integer) as day, true as listed,
                weekly_units_sold / 7 as demand
            from demand_targets cross join range(7) as days(d)
            """
        ).to_arrow_table()
    world = World(tmp_path)
    pq.write_table(truth, world.truth)
    dataset = PublishedDataset(tmp_path, "forecast_dataset", 1)
    dataset.publish(
        LAST_SNAPSHOT,
        {**tables, "demand_features": features},
        Provenance(landing_moment(LAST_SNAPSHOT), {}),
    )
    judged = {
        what: (with_marks, without) for what, with_marks, without in judge_marks(dataset, world)
    }
    assert set(judged) == {"all series", "series that ran out before"}
    for with_marks, without in judged.values():
        assert (with_marks.wape, with_marks.bias) == pytest.approx((0, 0), abs=1e-4)
        assert (without.wape, without.bias) == pytest.approx((0.5, -0.5), abs=1e-4)
