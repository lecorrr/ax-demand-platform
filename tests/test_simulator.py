"""The invented chain."""

from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

import duckdb
import pytest
from support import SEED, digests

from axdemand.errors import SimulationError
from axdemand.simulator.chain import Size
from axdemand.simulator.world import World, build_world

MONDAY = date(2026, 3, 2)


def test_the_same_seed_makes_the_same_chain(tiny_world: World, tmp_path: Path) -> None:
    again = digests(build_world(tmp_path / "again", "tiny", SEED))
    assert len(again) > 5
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


def test_a_folder_without_a_chain_says_what_to_do(tmp_path: Path) -> None:
    with pytest.raises(SimulationError, match="no invented chain in"):
        World(tmp_path).state()
    (tmp_path / "world.json").write_text('{"size": "tiny"}')
    with pytest.raises(SimulationError, match="not a saved chain"):
        World(tmp_path).open_journal()
    with pytest.raises(SimulationError, match="no size 'huge': choose from tiny, demo"):
        build_world(tmp_path, "huge", SEED)
