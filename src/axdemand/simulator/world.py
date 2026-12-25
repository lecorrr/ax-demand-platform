"""A chain saved in a folder: its journal of AX changes, the truth, and what time it is there."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from pydantic import BaseModel, ConfigDict, ValidationError

from axdemand.errors import SimulationError
from axdemand.folders import write_whole
from axdemand.nights import landing_moment
from axdemand.simulator.ax_rows import write_journal
from axdemand.simulator.chain import Chain, Size, build_chain
from axdemand.simulator.days import ChainPlayer, Truth

SIZES = {
    # For tests: half a year before the first landing.
    "tiny": Size(3, 18, date(2025, 9, 1), date(2026, 3, 2), date(2026, 3, 30)),
    # Four years, so that a forecast a year ahead can be trained and then checked.
    "demo": Size(12, 120, date(2022, 11, 7), date(2026, 11, 2), date(2026, 11, 30)),
    # For stress tests: ten times the demo.
    "large": Size(100, 150, date(2022, 11, 7), date(2026, 11, 2), date(2026, 11, 30)),
}


TRUTH_DAYS_AT_ONCE = 91


class WorldState(BaseModel):
    """What a world is made of, and the last night that has begun in it."""

    model_config = ConfigDict(extra="forbid")

    size: str
    seed: int
    go_live: date
    ends: date
    night: date
    # Troubles of the present night, see faults.py.
    carrier_is_down: bool = False
    changes_are_lost: bool = False


@dataclass(frozen=True)
class World:
    """The folder of a saved chain."""

    folder: Path

    @property
    def journal(self) -> Path:
        return self.folder / "journal.duckdb"

    @property
    def truth(self) -> Path:
        return self.folder / "truth.parquet"

    @property
    def is_built(self) -> bool:
        """Whether there is a chain: its state is saved last."""
        return (self.folder / "world.json").is_file()

    def state(self) -> WorldState:
        path = self.folder / "world.json"
        try:
            return WorldState.model_validate_json(path.read_bytes())
        except FileNotFoundError as error:
            raise SimulationError(
                f"no invented chain in {self.folder}: run `axd sim build`"
            ) from error
        except ValidationError as error:
            raise SimulationError(f"{path}: not a saved chain") from error

    def save_state(self, state: WorldState) -> None:
        write_whole(self.folder / "world.json", state.model_dump_json(indent=2) + "\n")

    def open_journal(self, *, to_change: bool = False) -> duckdb.DuckDBPyConnection:
        self.state()
        return duckdb.connect(str(self.journal), read_only=not to_change)

    def next_night(self) -> date:
        """The night after the present one; raises when the chain's days are over."""
        state = self.state()
        if state.night >= state.ends:
            raise SimulationError(f"the invented chain ends on {state.ends}; build a new one")
        return state.night + timedelta(days=1)


class SimulatedClock:
    """The chain's own time: it is always 05:00 of the last night that has begun."""

    def __init__(self, world: World) -> None:
        self._world = world

    def now(self) -> datetime:
        return landing_moment(self._world.state().night)


def build_world(folder: Path, size: str, seed: int) -> World:
    """Invent a chain, play its days and save it, with the clock at the first landing."""
    if size not in SIZES:
        raise SimulationError(f"no size {size!r}: choose from {', '.join(SIZES)}")
    folder.mkdir(parents=True, exist_ok=True)
    world = World(folder)
    for path in (world.journal, world.truth, folder / "world.json"):
        path.unlink(missing_ok=True)
    chain = build_chain(SIZES[size], seed)
    player = ChainPlayer(chain, seed)
    player.play()
    _write_truth(chain, player.truth, world.truth)
    log = player.log
    # The days are in the log and on disk now, and the journal needs the room.
    del player
    with duckdb.connect(str(world.journal)) as connection:
        write_journal(connection, chain, log)
    go_live, ends = SIZES[size].go_live, SIZES[size].ends
    # Saved last: a world without a state is one whose building was cut short.
    world.save_state(WorldState(size=size, seed=seed, go_live=go_live, ends=ends, night=go_live))
    return world


def _write_truth(chain: Chain, truth: Truth, path: Path) -> None:
    """One row per store, item and day the item was listed or in stock."""
    schema = _truth_of(chain, truth, slice(0, 0)).schema
    with pq.ParquetWriter(path, schema, compression="zstd") as writer:
        for first in range(0, chain.size.day_count, TRUTH_DAYS_AT_ONCE):
            writer.write_table(_truth_of(chain, truth, slice(first, first + TRUTH_DAYS_AT_ONCE)))


def _truth_of(chain: Chain, truth: Truth, days: slice) -> pa.Table:
    """The rows of some days."""
    where = np.nonzero(truth.listed[days] | (truth.book_close[days] > 0))
    day, store, item = where
    columns = {
        "day": pa.array(np.datetime64(chain.size.opens) + (days.start + day)),
        "location_id": pa.DictionaryArray.from_arrays(store, list(chain.stores.codes)),
        "item_id": pa.DictionaryArray.from_arrays(item, list(chain.items.codes)),
        "listed": pa.array(truth.listed[days][where]),
        # A web order that is given up is neither demand nor a sale in the end.
        "demand": pa.array((truth.demand[days] - truth.given_up[days])[where]),
        "sold": pa.array((truth.sold[days] - truth.given_up[days])[where]),
        "shelf_open": pa.array(truth.shelf_open[days][where]),
        "shelf_close": pa.array(truth.shelf_close[days][where]),
        "book_close": pa.array(truth.book_close[days][where]),
    }
    return pa.table(columns)
