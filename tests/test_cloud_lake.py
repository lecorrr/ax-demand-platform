"""The lake in a bucket: one chain of whole nights, whoever lands them and wherever they stop."""

import itertools
import shutil
from collections.abc import Callable
from contextlib import nullcontext, suppress
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from support import Chain, InBetween, Killed, KilledAfter, MemoryBucket

from axdemand.cloud_lake import CloudLake
from axdemand.contracts import ax_tables
from axdemand.errors import BucketError, LandingError, NightTaken
from axdemand.lake import Lake, Manifest, check_lake
from axdemand.landing import land_ax
from axdemand.nights import landing_moment
from axdemand.simulator.faults import begin_next_night

FIRST, SECOND, THIRD = date(2026, 3, 2), date(2026, 3, 3), date(2026, 3, 4)
# One that is read whole and one that is read by its changes. More would only take longer.
TABLES = [ax_tables()[name] for name in ("INVENTLOCATION", "INVENTTRANS")]

SECONDS = itertools.count(1)


@dataclass(frozen=True)
class ClockAt:
    """A clock in some night. No two landings read AX at the same moment, so no two are the same."""

    night: date

    def now(self) -> datetime:
        return landing_moment(self.night) + timedelta(seconds=next(SECONDS))


@dataclass(frozen=True)
class Machine:
    """A computer that lands into the bucket. It has a copy of the lake and reads the common AX."""

    chain: Chain
    lake: Lake

    def land(self, night: date) -> Manifest:
        return land_ax(self.chain.platform.ax, TABLES, self.lake, night, ClockAt(night))

    def refresh(self) -> None:
        with self.lake.lock("ax"):
            self.lake.refresh("ax")

    @property
    def holds(self) -> dict[str, bytes]:
        """Every landed file in the copy, by its path."""
        found = self.lake.root.rglob("night=*/*")
        return {str(path.relative_to(self.lake.root)): path.read_bytes() for path in found}


@pytest.fixture
def machine(chain: Chain, tmp_path: Path) -> Callable[[str, Any], Machine]:
    return lambda name, bucket: Machine(chain, CloudLake(tmp_path / name / "lake", bucket))


type NewMachine = Callable[[str, Any], Machine]


def is_one_chain(bucket: MemoryBucket) -> list[date]:
    """The nights of the log. Each went on from the one before, and all their files are there."""
    manifests = [
        Manifest.model_validate_json(bucket.read(name)) for name in bucket.listing("ax/log/")
    ]
    nights = [manifest.night for manifest in manifests]
    assert list(bucket.listing("ax/log/")) == [
        f"ax/log/{n:05}.json" for n in range(1, len(nights) + 1)
    ]
    assert [manifest.after for manifest in manifests] == [None, *nights][: len(nights)]
    assert nights == sorted(set(nights))
    for manifest in manifests:
        for name, table in manifest.tables.items():
            assert f"ax/night={manifest.night}/{name}-{table.sha256[:16]}.parquet" in bucket.objects
    return nights


def test_a_night_is_its_files_and_then_a_numbered_manifest(machine: NewMachine) -> None:
    bucket = MemoryBucket()
    here = machine("here", bucket)
    manifest = here.land(FIRST)
    *files, entry = bucket.objects
    assert entry == "ax/log/00001.json"
    assert sorted(files) == sorted(
        f"ax/night=2026-03-02/{name}-{table.sha256[:16]}.parquet"
        for name, table in manifest.tables.items()
    )
    assert bucket.objects[entry] == here.holds["ax/night=2026-03-02/manifest.json"]
    assert here.lake.address == "memory://lake"


def test_a_machine_that_knows_nothing_gets_every_night_as_it_was_landed(
    chain: Chain, machine: NewMachine
) -> None:
    bucket = MemoryBucket()
    here, there = machine("here", bucket), machine("there", bucket)
    here.land(FIRST)
    begin_next_night(chain.platform.world)
    # It goes on from a night that it has never seen before.
    manifest = there.land(SECOND)
    assert (manifest.after, manifest.tables["INVENTTRANS"].mode) == (FIRST, "changes")
    assert here.land(SECOND) == manifest
    assert here.holds == there.holds
    assert check_lake(here.lake, "ax") == check_lake(there.lake, "ax") == 2


def test_a_landing_killed_after_any_call_is_there_whole_or_not_at_all(
    chain: Chain, machine: NewMachine
) -> None:
    before = MemoryBucket()
    machine("before", before).land(FIRST)
    begin_next_night(chain.platform.world)
    for calls in itertools.count(1):
        bucket = MemoryBucket(before.objects)
        killed = False
        try:
            machine(f"dying-{calls}", KilledAfter(bucket, calls)).land(SECOND)
        except Killed:
            killed = True
        was_landed = is_one_chain(bucket) == [FIRST, SECOND]
        other = machine(f"other-{calls}", bucket)
        other.refresh()
        assert other.lake.nights("ax") == ([FIRST, SECOND] if was_landed else [FIRST])
        other.land(SECOND)
        assert is_one_chain(bucket) == [FIRST, SECOND]
        # And when the machine is on again, it has the same as the one that went on without it.
        again = machine(f"dying-{calls}", bucket)
        again.land(SECOND)
        assert again.holds == other.holds
        assert check_lake(again.lake, "ax") == 2
        if not killed:
            break
    # The list, a manifest and three files to fetch, three files and a manifest to send.
    assert calls == 9 + 1


def test_two_machines_that_land_a_night_at_once_have_landed_it_once(
    chain: Chain, machine: NewMachine
) -> None:
    before = MemoryBucket()
    machine("before", before).land(FIRST)
    begin_next_night(chain.platform.world)
    for calls in itertools.count(1):
        bucket = MemoryBucket(before.objects)
        fast = machine(f"fast-{calls}", bucket)
        between = InBetween(bucket, calls, partial(fast.land, SECOND))
        slow = machine(f"slow-{calls}", between)
        manifest = slow.land(SECOND)
        assert is_one_chain(bucket) == [FIRST, SECOND]
        assert manifest == Manifest.model_validate_json(bucket.read("ax/log/00002.json"))
        if not between.has_happened:
            break
        assert slow.holds == fast.holds
    assert calls == 9 + 1


@pytest.mark.parametrize("landed", [[SECOND, THIRD], [THIRD]])
def test_a_landing_that_wakes_up_a_night_later_changes_nothing(
    chain: Chain, machine: NewMachine, tmp_path: Path, landed: list[date]
) -> None:
    before = MemoryBucket()
    machine("before", before).land(FIRST)
    begin_next_night(chain.platform.world)
    for calls in itertools.count(1):
        bucket = MemoryBucket(before.objects)
        own = chain.copy_to(tmp_path / f"chain-{calls}")
        other = Machine(own, CloudLake(tmp_path / f"other-{calls}", bucket))

        def the_night_passes(own: Chain = own, other: Machine = other) -> None:
            for night in landed:
                if night == THIRD:
                    begin_next_night(own.platform.world)
                other.land(night)

        between = InBetween(bucket, calls, the_night_passes)
        asleep = Machine(own, CloudLake(tmp_path / f"asleep-{calls}", between))
        with suppress(LandingError) if SECOND not in landed else nullcontext():
            asleep.land(SECOND)
        if not between.has_happened:
            break
        # Its night was not in the log when it fell asleep, so the nights of the other count.
        assert is_one_chain(bucket) == [FIRST, *landed]
        assert asleep.lake.nights("ax") == [FIRST, *landed]
    assert calls == 9 + 1


def test_whoever_is_overtaken_three_times_gives_up(chain: Chain, machine: NewMachine) -> None:
    bucket = MemoryBucket()
    # Each time it is about to take a number, a machine with a slow clock lands an earlier night.
    earlier = iter([date(2026, 2, 26), date(2026, 2, 27), date(2026, 2, 28)])
    other = machine("other", bucket)

    class AlwaysTooLate:
        address = MemoryBucket.address

        def __getattr__(self, name: str) -> Callable[..., Any]:
            def call(*args: Any) -> Any:
                if name == "create" and "/log/" in args[0]:
                    other.land(next(earlier))
                return getattr(bucket, name)(*args)

            return call

    late = machine("late", AlwaysTooLate())
    with pytest.raises(
        NightTaken, match=r"^ax: another machine has landed meanwhile: memory://lake"
    ):
        late.land(FIRST)
    assert is_one_chain(bucket) == [date(2026, 2, 26), date(2026, 2, 27), date(2026, 2, 28)]


# A lake from before there was a bucket ------------------------------------------------------------


def a_folder_with_nights(chain: Chain, root: Path) -> Machine:
    here = Machine(chain, Lake(root))
    here.land(FIRST)
    begin_next_night(chain.platform.world)
    here.land(SECOND)
    return here


def test_a_lake_that_is_there_moves_to_the_bucket_wherever_that_is_cut_off(
    chain: Chain, tmp_path: Path
) -> None:
    old = a_folder_with_nights(chain, tmp_path / "old")
    for calls in itertools.count(1):
        bucket = MemoryBucket()
        try:
            Machine(chain, CloudLake(old.lake.root, KilledAfter(bucket, calls))).refresh()  # type: ignore[arg-type]
        except Killed:
            assert is_one_chain(bucket) in ([], [FIRST], [FIRST, SECOND])
            Machine(chain, CloudLake(old.lake.root, bucket)).refresh()
        else:
            break
        assert is_one_chain(bucket) == [FIRST, SECOND]
        new = Machine(chain, CloudLake(tmp_path / f"new-{calls}", bucket))
        new.refresh()
        assert new.holds == old.holds
    # The list, and twice three files and a manifest.
    assert calls == 9 + 1


def test_a_night_that_was_landed_without_the_bucket_follows_later(
    chain: Chain, tmp_path: Path
) -> None:
    bucket = MemoryBucket()
    here = Machine(chain, CloudLake(tmp_path / "lake", bucket))
    here.land(FIRST)
    begin_next_night(chain.platform.world)
    Machine(chain, Lake(tmp_path / "lake")).land(SECOND)
    begin_next_night(chain.platform.world)
    here.land(THIRD)
    assert is_one_chain(bucket) == [FIRST, SECOND, THIRD]


@pytest.mark.parametrize("file", ["INVENTTRANS.parquet", "manifest.json"])
def test_a_damaged_night_is_not_sent_nor_what_follows_it(
    chain: Chain, tmp_path: Path, file: str
) -> None:
    old = a_folder_with_nights(chain, tmp_path / "old")
    (old.lake.folder("ax", FIRST) / file).write_bytes(b"what a dying disk leaves")
    bucket = MemoryBucket()
    with pytest.raises(LandingError, match=f"^ax: night=2026-03-02 is damaged, .* sent: {file}$"):
        Machine(chain, CloudLake(old.lake.root, bucket)).refresh()
    assert bucket.objects == {}


def test_a_folder_that_is_no_night_is_not_sent(chain: Chain, tmp_path: Path) -> None:
    (tmp_path / "ax" / "night=20260302").mkdir(parents=True)
    with pytest.raises(LandingError, match="night=20260302 is damaged"):
        Machine(chain, CloudLake(tmp_path, MemoryBucket())).refresh()


def test_two_lakes_are_never_made_into_one(chain: Chain, machine: NewMachine) -> None:
    bucket, wrong = MemoryBucket(), MemoryBucket()
    here, there = machine("here", bucket), machine("there", wrong)
    here.land(FIRST)
    there.land(FIRST)
    begin_next_night(chain.platform.world)
    here.land(SECOND)
    pointed_here = Machine(chain, CloudLake(there.lake.root, bucket))
    before, copy = dict(bucket.objects), there.holds
    with pytest.raises(LandingError, match=r"^ax: memory://lake has other nights than night=2026"):
        pointed_here.land(SECOND)
    assert (bucket.objects, there.holds) == (before, copy)
    # What the message says to do.
    shutil.rmtree(there.lake.folder("ax", FIRST))
    pointed_here.land(SECOND)
    assert pointed_here.holds == here.holds


# A bucket that is not as it was left -------------------------------------------------------------


def test_the_last_night_can_be_taken_back_by_hand(chain: Chain, machine: NewMachine) -> None:
    """As docs/google-cloud.md says: its folder here, and then its number in the bucket."""
    bucket = MemoryBucket()
    here = machine("here", bucket)
    here.land(FIRST)
    begin_next_night(chain.platform.world)
    taken_back = here.land(SECOND)
    shutil.rmtree(here.lake.folder("ax", SECOND))
    del bucket.objects["ax/log/00002.json"]
    assert here.land(SECOND) != taken_back
    assert is_one_chain(bucket) == [FIRST, SECOND]
    new = machine("new", bucket)
    new.refresh()
    assert new.holds == here.holds


def test_a_night_in_the_middle_of_the_log_is_missed(chain: Chain, machine: NewMachine) -> None:
    bucket = MemoryBucket()
    here = machine("here", bucket)
    here.land(FIRST)
    begin_next_night(chain.platform.world)
    here.land(SECOND)
    del bucket.objects["ax/log/00001.json"]
    for name in ("here", "new"):
        with pytest.raises(
            LandingError, match=r"^memory://lake/ax/log/00001.json is gone, and the"
        ):
            machine(name, bucket).refresh()


def test_what_the_bucket_has_lost_or_changed_is_named(chain: Chain, machine: NewMachine) -> None:
    bucket = MemoryBucket()
    here = machine("here", bucket)
    here.land(FIRST)
    _, gone, changed = bucket.listing("ax/night=")
    del bucket.objects[gone]
    bucket.objects[changed] += b"!"
    with pytest.raises(LandingError) as raised:
        check_lake(here.lake, "ax")
    assert str(raised.value) == f"ax: missing or changed in memory://lake: {gone}, {changed}"


def test_a_night_that_is_not_as_it_was_landed_is_not_fetched(
    chain: Chain, machine: NewMachine
) -> None:
    bucket = MemoryBucket()
    machine("here", bucket).land(FIRST)
    _, gone, changed = bucket.listing("ax/night=")
    del bucket.objects[gone]
    new = machine("new", bucket)
    with pytest.raises(BucketError, match=f"there is no {gone}"):
        new.refresh()
    bucket.objects[gone] = b"not what was landed"
    bucket.objects[changed] += b"!"
    with pytest.raises(LandingError, match=f"^memory://lake: damaged: {gone}, {changed}$"):
        new.refresh()
    assert new.holds == {}


def test_a_manifest_that_nobody_can_read_is_named(chain: Chain, machine: NewMachine) -> None:
    bucket = MemoryBucket({"ax/log/00001.json": b"{}"})
    with pytest.raises(LandingError, match=r"^memory://lake/ax/log/00001.json: not a readable"):
        machine("here", bucket).land(FIRST)
    # It may come from anybody who can write there, so a file is a name and never a way out.
    other = MemoryBucket()
    machine("other", other).land(FIRST)
    text = other.objects["ax/log/00001.json"].replace(b"INVENTTRANS.parquet", b"../../../x.parquet")
    with pytest.raises(LandingError, match="not a readable manifest"):
        machine("new", MemoryBucket({**other.objects, "ax/log/00001.json": text})).refresh()


def test_only_an_empty_path_takes_a_new_chain(chain: Chain, machine: NewMachine) -> None:
    bucket = MemoryBucket()
    here = machine("here", bucket)
    here.land(FIRST)
    with pytest.raises(LandingError, match=r"^memory://lake holds the nights of another"):
        here.lake.clear()
    assert here.lake.nights("ax") == [FIRST]
    bucket.objects.clear()
    here.lake.clear()
    assert here.lake.nights("ax") == []
    here.lake.clear()  # there may be nothing yet
