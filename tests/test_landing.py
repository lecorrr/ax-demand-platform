"""Landing: a night appears whole or not at all, and the next one goes on where it stopped."""

import shutil
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from support import Chain, page_version

from axdemand.contracts import Table, ax_tables
from axdemand.errors import FolderError, LandingError, SourceError, WrongNight
from axdemand.folders import folder_lock
from axdemand.lake import Lake, Manifest, check_lake, in_short
from axdemand.landing import land_ax, land_carrier
from axdemand.nights import ONE_DAY, landing_moment
from axdemand.sources.ax import AxSnapshot, AxSource, Position

TABLES = list(ax_tables().values())


def land(chain: Chain, ax: AxSource | None = None) -> Manifest:
    platform = chain.platform
    return land_ax(ax or platform.ax, TABLES, platform.lake, platform.night, platform.clock)


def query(text: str) -> list[tuple[Any, ...]]:
    with duckdb.connect() as connection:
        return connection.execute(text).fetchall()


class Changed:
    """AX with something wrong with it."""

    def __init__(
        self, ax: AxSource, *, breaks_at: str = "", history: str = "replay", kept_since: int = 0
    ) -> None:
        self._ax, self._breaks_at, self._history = ax, breaks_at, history
        self._kept_since = kept_since

    def check(self, tables: list[Table]) -> None:
        assert tables == TABLES, "every table is compared with the contract before it is read"

    @contextmanager
    def snapshot(self) -> Iterator[AxSnapshot]:
        with self._ax.snapshot() as snapshot:
            version = snapshot.position.version
            snapshot.position = Position(version=version, history=self._history)
            read = snapshot.rows

            def rows(table: Table) -> pa.RecordBatchReader:
                if table.name == self._breaks_at:
                    raise SourceError("the line is dead")
                return read(table)

            def kept_since(table: Table) -> int:
                return self._kept_since if table.name == "INVENTTRANS" else 0

            snapshot.rows = rows  # type: ignore[method-assign]
            snapshot.kept_since = kept_since  # type: ignore[method-assign]
            yield snapshot


def test_a_night_is_a_folder_with_every_table_and_what_the_manifest_says(chain: Chain) -> None:
    manifest = land(chain)
    folder = chain.platform.lake.folder("ax", manifest.night)
    assert manifest.source == "ax"
    assert set(manifest.tables) == {*ax_tables(), "landed_tables"}
    for name, table in manifest.tables.items():
        found = query(f"select count(*), min(_night), max(_night) from '{folder}/{name}.parquet'")
        assert found == [(table.rows, manifest.night, manifest.night)], name
    assert manifest.tables["INVENTTRANS"].rows > 1000
    listed = query(f"select table_name, mode, row_count from '{folder}/landed_tables.parquet'")
    assert listed == [(name, "full", manifest.tables[name].rows) for name in ax_tables()]
    lines = (folder / "manifest.json").read_text(encoding="utf-8").splitlines()
    assert lines[:2] == ["{", '  "source": "ax",'], "a person has to read it too"
    movements = folder / "INVENTTRANS.parquet"
    assert pq.read_metadata(movements).row_group(0).column(0).compression == "ZSTD"
    assert page_version(movements) == 1


def test_landing_a_night_again_changes_nothing(chain: Chain) -> None:
    first = land(chain)
    path = chain.platform.lake.folder("ax", first.night) / "INVENTTRANS.parquet"
    before = path.stat().st_mtime_ns
    assert land(chain) == first
    assert path.stat().st_mtime_ns == before


def test_landings_of_one_night_at_the_same_time_are_one_landing(chain: Chain) -> None:
    """Whoever comes second waits, and must look again what is there when it is let in."""
    with ThreadPoolExecutor(3) as pool:
        manifests = list(pool.map(land, [chain] * 3))
    assert manifests == [manifests[0]] * 3
    assert chain.platform.lake.nights("ax") == [chain.platform.night]


class Slow:
    """A source and the clock beside it. When it has answered, the next night has begun."""

    def __init__(self, source: object, night: date) -> None:
        self._source, self._night = source, night

    def now(self) -> datetime:
        return landing_moment(self._night)

    def __getattr__(self, name: str) -> Any:
        self._night += ONE_DAY
        return getattr(self._source, name)


def test_rows_that_come_when_the_night_is_over_are_not_filed_under_it(chain: Chain) -> None:
    """The server took until the next morning, or this computer was asleep."""
    platform, night = chain.platform, chain.platform.night
    over = f"night {night} cannot be landed: it is night"
    ax: Any = Slow(platform.ax, night)
    with pytest.raises(WrongNight, match=over):
        land_ax(ax, TABLES, platform.lake, night, ax)
    carrier: Any = Slow(platform.carrier, night)
    with pytest.raises(WrongNight, match=over):
        land_carrier(carrier, platform.lake, night, carrier)
    assert platform.lake.nights("ax") == platform.lake.nights("carrier") == []


def test_a_night_from_a_clock_that_was_ahead_is_in_the_way(chain: Chain) -> None:
    platform, night = chain.platform, chain.platform.night
    ahead: Any = SimpleNamespace(now=lambda: landing_moment(night + ONE_DAY))
    land_ax(platform.ax, TABLES, platform.lake, night + ONE_DAY, ahead)
    before = f"^night {night} is before the last landed one, {night + ONE_DAY}$"
    with pytest.raises(LandingError, match=before):
        land(chain)


def test_nothing_lands_while_the_lake_is_held_and_a_landing_is_waited_for(
    chain: Chain, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("axdemand.lake.LANDING_TIMEOUT_S", 0)
    platform = chain.platform
    for source, land in (("ax", platform.land_ax), ("carrier", platform.land_carrier)):
        in_use = f"another process is at work in .*/{source}$"
        with platform.lake.lock(), pytest.raises(FolderError, match=in_use):
            land(platform.night)
        assert platform.lake.nights(source) == []
        with (
            folder_lock(platform.lake.root / source, wait_s=0),
            pytest.raises(FolderError, match=in_use),
            platform.lake.lock(),
        ):
            pytest.fail("a night would be landed meanwhile")


def test_the_first_night_reads_everything_and_the_next_only_what_changed(chain: Chain) -> None:
    first = land(chain)
    chain.next_night()
    second = chain.platform.lake.manifest("ax", chain.platform.night)
    by_changes = {table.name for table in TABLES if table.load == "changes"}
    for name in ax_tables():
        assert first.tables[name].mode == "full"
        assert second.tables[name].mode == ("changes" if name in by_changes else "full"), name
    assert 0 < second.tables["INVENTTRANS"].rows < first.tables["INVENTTRANS"].rows / 10
    assert _operations(chain, first) == {"F"}
    assert _operations(chain, second) == {"I", "U"}


def _operations(chain: Chain, night: Manifest) -> set[object]:
    """What the rows of the ledger say was done to them. F is a row of a whole table."""
    folder = chain.platform.lake.folder("ax", night.night)
    return {row[0] for row in query(f"select distinct _op from '{folder}/INVENTTRANS.parquet'")}


def test_a_day_on_which_nobody_did_anything_has_no_changes(chain: Chain) -> None:
    """Its version is that of the night before, which does not mean that changes were lost."""

    class ADayLater:
        def now(self) -> datetime:
            return platform.clock.now() + timedelta(days=1)

    platform = chain.platform
    land(chain)
    tomorrow = platform.night + timedelta(days=1)
    trans = land_ax(platform.ax, TABLES, platform.lake, tomorrow, ADayLater()).tables["INVENTTRANS"]
    assert (trans.mode, trans.rows) == ("changes", 0)


def test_a_landing_that_breaks_off_leaves_nothing_behind(chain: Chain) -> None:
    platform = chain.platform
    with pytest.raises(SourceError, match="the line is dead"):
        land(chain, Changed(platform.ax, breaks_at=TABLES[-1].name))
    assert platform.lake.nights("ax") == []
    left = [path.name for path in (platform.lake.root / "ax").iterdir() if path.name != ".lock"]
    assert left == []
    assert land(chain).night == platform.night


def test_what_a_killed_landing_left_is_not_taken_for_a_night(chain: Chain) -> None:
    platform = chain.platform
    left = platform.lake.root / "ax" / f".incoming-night={platform.night}"
    left.mkdir(parents=True)
    (left / "OLD.parquet").write_bytes(b"half a file")
    assert platform.lake.nights("ax") == []
    manifest = land(chain)
    assert "OLD" not in manifest.tables
    assert not (platform.lake.folder("ax", manifest.night) / "OLD.parquet").exists()


def test_nights_that_were_missed_come_with_the_next_one(chain: Chain) -> None:
    """After an outage the lake says the same about AX as if there had been none."""
    from axdemand.simulator.faults import begin_next_night

    chain.land()
    other = chain.copy_to(chain.platform.settings.data_dir.with_name("after-an-outage"))
    for _ in range(4):
        chain.next_night()
        begin_next_night(other.platform.world)
    other.land()
    assert len(other.platform.lake.nights("ax")) == 2
    assert _known(other, "INVENTTRANS") == _known(chain, "INVENTTRANS")
    assert _known(other, "SALESLINE") == _known(chain, "SALESLINE")


def _known(chain: Chain, table: str) -> set[tuple[object, ...]]:
    """The rows AX has now, put together from every landed night."""
    files = chain.platform.lake.root / "ax" / "*" / f"{table}.parquet"
    return set(
        query(
            f"""
            select columns(lambda c: c not in ('_night', '_op'))
            from read_parquet('{files}', hive_partitioning = false)
            qualify row_number() over (partition by RECID order by _night desc) = 1 and _op <> 'D'
            """
        )
    )


def test_when_sql_server_forgot_the_changes_a_table_is_read_whole(chain: Chain) -> None:
    chain.land()
    chain.next_night("lost-changes")
    manifest = chain.platform.lake.manifest("ax", chain.platform.night)
    trans, items = manifest.tables["INVENTTRANS"], manifest.tables["INVENTTABLE"]
    assert (trans.mode, items.mode) == ("full", "full")
    assert trans.reason is not None
    assert trans.reason.startswith("SQL Server remembers changes after")
    assert items.reason is None, "this one is always read whole"
    chain.next_night()
    after = chain.platform.lake.manifest("ax", chain.platform.night).tables["INVENTTRANS"]
    assert (after.mode, after.reason) == ("changes", None), "the night after is an ordinary one"


def test_a_record_of_changes_that_begins_where_the_last_landing_ended_may_miss_some(
    chain: Chain,
) -> None:
    """Tracking was switched off and on again. What changed between is nowhere, and the version of
    the database has not moved."""
    from axdemand.simulator.faults import begin_next_night

    landed = land(chain).position
    assert landed is not None
    begin_next_night(chain.platform.world)
    tables = land(chain, Changed(chain.platform.ax, kept_since=landed.version)).tables
    assert (tables["INVENTTRANS"].mode, tables["SALESLINE"].mode) == ("full", "changes")


def test_a_database_restored_from_a_backup_is_read_whole(chain: Chain) -> None:
    """Its versions may have passed the last landed one by now, so they alone do not show it."""
    from axdemand.simulator.faults import begin_next_night

    land(chain)
    begin_next_night(chain.platform.world)
    restored = Changed(chain.platform.ax, history="after the restore")
    trans = land(chain, restored).tables["INVENTTRANS"]
    assert (trans.mode, trans.reason) == ("full", "the database was restored from a backup")
    begin_next_night(chain.platform.world)
    assert land(chain, restored).tables["INVENTTRANS"].mode == "changes"


def test_every_damaged_file_is_found(chain: Chain) -> None:
    manifest = land(chain)
    lake = chain.platform.lake
    assert check_lake(lake, "ax") == 1
    folder = lake.folder("ax", manifest.night)
    gone, changed = folder / "INVENTDIM.parquet", folder / "INVENTTRANS.parquet"
    gone.unlink()
    changed.write_bytes(changed.read_bytes()[:-1] + b"x")
    named = r"night=2026-03-02/INVENTDIM\.parquet, night=2026-03-02/INVENTTRANS\.parquet$"
    with pytest.raises(LandingError, match=f"ax: missing or damaged: {named}"):
        check_lake(lake, "ax")


def test_a_disk_that_lost_everything_is_said_in_one_line(chain: Chain) -> None:
    lake, folder = chain.platform.lake, chain.platform.lake.folder("ax", land(chain).night)
    for file in folder.glob("*.parquet"):
        file.unlink()
    with pytest.raises(LandingError, match=r"missing or damaged: .*\.parquet and \d+ more$"):
        check_lake(lake, "ax")


@pytest.mark.parametrize("left", ["", "{}"], ids=["none", "empty"])
def test_a_night_without_its_manifest_is_named(chain: Chain, left: str) -> None:
    """dbt reads every folder of the lake, whether or not the platform calls it a night."""
    lake, manifest = chain.platform.lake, land(chain)
    path = lake.folder("ax", manifest.night) / "manifest.json"
    path.unlink()
    if left:
        path.write_text(left, encoding="utf-8")
    with pytest.raises(LandingError, match=r"missing or damaged: night=2026-03-02/manifest\.json$"):
        check_lake(lake, "ax")


@pytest.mark.parametrize(
    ("name", "said"),
    [
        ("night=2026-03-02.bak", r"night=2026-03-02\.bak is no night, and would be read as one$"),
        # Python takes both for dates, and the folder of the date that they mean is in order.
        ("night=20260302", r"ax: night=20260302 is no night, and would be read as one$"),
        ("night=2026-W10-1", r"ax: night=2026-W10-1 is no night, and would be read as one$"),
        ("night=2026-03-01", r"missing or damaged: night=2026-03-01/manifest\.json$"),
    ],
)
def test_a_copy_of_a_night_is_not_taken_for_another(chain: Chain, name: str, said: str) -> None:
    """Every row of it would be there twice."""
    lake, manifest = chain.platform.lake, land(chain)
    shutil.copytree(lake.folder("ax", manifest.night), lake.root / "ax" / name)
    assert lake.last("ax") == manifest
    with pytest.raises(LandingError, match=said):
        check_lake(lake, "ax")


def test_every_folder_that_is_no_night_is_named(tmp_path: Path) -> None:
    for name in ("night=1", "night=2"):
        (tmp_path / "ax" / name).mkdir(parents=True)
    with pytest.raises(LandingError, match=r"^ax: night=1, night=2 is no night"):
        check_lake(Lake(tmp_path), "ax")


def test_a_message_names_the_first_ten_and_counts_the_rest() -> None:
    names = [f"night={n}" for n in range(11)]
    ten = ", ".join(names[:10])
    assert [in_short(names[:n]) for n in (1, 10, 11)] == ["night=0", ten, f"{ten} and 1 more"]


def test_after_a_night_that_is_gone_everything_is_read_whole(chain: Chain) -> None:
    """The nights after it went on from where it stopped, so what it brought is in none of them."""
    platform = chain.platform
    chain.land()
    for _ in range(3):
        chain.next_night()
    for source in ("ax", "carrier"):
        shutil.rmtree(platform.lake.folder(source, date(2026, 3, 4)))
        gone = f"{source}: night=2026-03-04 is gone, and the nights after it went on from there"
        with pytest.raises(LandingError, match=gone):
            check_lake(platform.lake, source)
    chain.next_night()
    ax, carrier = (platform.lake.manifest(name, platform.night) for name in ("ax", "carrier"))
    why = "night 2026-03-04 is gone from the lake"
    assert {(table.mode, table.reason) for table in ax.tables.values()} == {
        ("full", why),
        ("full", None),
        ("changes", None),  # what is always read whole, and the list
    }
    assert (carrier.tables["shipments"].mode, carrier.tables["shipments"].reason) == ("full", why)
    assert ax.tables["INVENTTRANS"].reason == why
    assert (check_lake(platform.lake, "ax"), check_lake(platform.lake, "carrier")) == (4, 4)
    chain.next_night()
    for source, name in (("ax", "INVENTTRANS"), ("carrier", "shipments")):
        table = platform.lake.manifest(source, platform.night).tables[name]
        assert (table.mode, table.reason) == ("changes", None), "the night after is an ordinary one"
        assert check_lake(platform.lake, source) == 5


def test_the_first_night_cannot_be_taken_away_either(chain: Chain) -> None:
    lake, first = chain.platform.lake, land(chain)
    chain.next_night()
    shutil.rmtree(lake.folder("ax", first.night))
    with pytest.raises(LandingError, match=r"ax: night=2026-03-02 is gone"):
        check_lake(lake, "ax")


def test_a_manifest_of_another_night_is_not_taken_for_this_ones(chain: Chain) -> None:
    lake, landed, before = chain.platform.lake, land(chain).night, date(2026, 3, 1)
    shutil.copytree(lake.folder("ax", landed), lake.folder("ax", before))
    with pytest.raises(LandingError, match=r"manifest\.json belongs to ax, night 2026-03-02$"):
        lake.manifest("ax", before)


def test_a_manifest_that_cannot_be_read_is_named(tmp_path: Path) -> None:
    lake, night = Lake(tmp_path), date(2026, 3, 2)
    lake.folder("ax", night).mkdir(parents=True)
    said = r"night=2026-03-02/manifest\.json: not a readable manifest$"
    with pytest.raises(LandingError, match=said):
        lake.manifest("ax", night)
    (lake.folder("ax", night) / "manifest.json").write_text("{}", encoding="utf-8")
    with pytest.raises(LandingError, match=said):
        lake.manifest("ax", night)
