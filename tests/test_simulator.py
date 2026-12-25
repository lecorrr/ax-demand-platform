"""The invented chain: the same for the same seed, and its AX agrees with itself."""

from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

import duckdb
import pytest
from support import SEED, Chain, digests

from axdemand.errors import SimulationError
from axdemand.simulator.ax_rows import require_fitting
from axdemand.simulator.chain import Size
from axdemand.simulator.faults import begin_next_night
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
    with pytest.raises(SimulationError, match="no invented chain in"):
        World(tmp_path).state()
    (tmp_path / "world.json").write_text('{"size": "tiny"}')
    with pytest.raises(SimulationError, match="not a saved chain"):
        World(tmp_path).open_journal()
    with pytest.raises(SimulationError, match="no size 'huge': choose from tiny, demo"):
        build_world(tmp_path, "huge", SEED)
