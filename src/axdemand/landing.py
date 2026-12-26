"""Landing: one night's rows of a source, written to the lake as one folder.

    lake/ax/night=2026-12-01/INVENTTRANS.parquet ... manifest.json

The folder appears complete or not at all and never changes afterwards. Its manifest says how far
the source was read, and that is where the next night goes on. There is no other record of the
position, so the two cannot disagree.

Every night holds only what is in no other, so the warehouse is right only if all of them are there
and as they were written. `check_lake` makes sure of it before each build.
"""

import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal

import pyarrow as pa
import pyarrow.parquet as pq
from pydantic import BaseModel, ConfigDict, ValidationError

from axdemand.contracts import Table
from axdemand.errors import ChangesLost, LandingError, WrongNight
from axdemand.folders import folder_lock, new_folder, sha256_of
from axdemand.nights import Clock, tonight
from axdemand.sources.ax import AxSnapshot, AxSource, Position
from axdemand.sources.carrier import CarrierClient, shipment_table

log = logging.getLogger(__name__)

Mode = Literal["full", "changes"]

# A second landing of the same night waits for the first, and then finds it done. Both wait for a
# build that reads the lake.
LANDING_TIMEOUT_S = 3600
# Asked for again each night. The carrier's clock may be behind ours, or in another time zone than
# it says, and a change missed for that reason would stay unknown until the shipment's next one.
CARRIER_OVERLAP = timedelta(days=1)
CARRIER_STARTS = datetime(2020, 1, 1, tzinfo=UTC)

# How many damaged files a message names. A disk that fails damages all of them.
FILES_NAMED = 10
# The list of a night's tables, which is a table itself.
CONTENTS = "landed_tables"
CONTENTS_SCHEMA = pa.schema(
    [("table_name", pa.string()), ("mode", pa.string()), ("row_count", pa.int64())]
)


class LandedTable(BaseModel):
    """What a night's manifest says about one of its files."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    file: str
    mode: Mode
    rows: int
    sha256: str
    # Why a table that is read by its changes was read whole.
    reason: str | None = None


class Manifest(BaseModel):
    """What a landed night holds and how far it read."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: str
    night: date
    # The landed night that this one went on from. The first one has none.
    after: date | None = None
    read_at: datetime
    # How far AX was read. The carrier is asked by time and has none.
    position: Position | None = None
    tables: dict[str, LandedTable]

    @property
    def rows(self) -> int:
        return sum(table.rows for table in self.tables.values())


@dataclass(frozen=True)
class Lake:
    """The folder the landed nights are in."""

    root: Path

    @contextmanager
    def lock(self) -> Iterator[None]:
        """Let no night land meanwhile. A landing that has begun is waited for."""
        with (
            folder_lock(self.root / "ax", wait_s=LANDING_TIMEOUT_S),
            folder_lock(self.root / "carrier", wait_s=LANDING_TIMEOUT_S),
        ):
            yield

    def folder(self, source: str, night: date) -> Path:
        return self.root / source / f"night={night.isoformat()}"

    def folders(self, source: str) -> dict[str, date | None]:
        """Every folder that dbt will read, for it goes by the name, and the night it stands for."""
        found: dict[str, date | None] = {}
        for path in sorted((self.root / source).glob("night=*")):
            try:
                night = date.fromisoformat(path.name.removeprefix("night="))
            except ValueError:
                night = None
            # Python also reads 20260302, and what is under that name is not what was landed.
            is_landed = night is not None and path == self.folder(source, night)
            found[path.name] = night if is_landed else None
        return found

    def nights(self, source: str) -> list[date]:
        """The landed nights, oldest first."""
        return [
            night
            for name, night in self.folders(source).items()
            if night and (self.root / source / name / "manifest.json").is_file()
        ]

    def manifest(self, source: str, night: date) -> Manifest:
        path = self.folder(source, night) / "manifest.json"
        try:
            manifest = Manifest.model_validate_json(path.read_bytes())
        except (OSError, ValidationError) as error:
            raise LandingError(f"{path}: not a readable manifest") from error
        if (manifest.source, manifest.night) != (source, night):
            raise LandingError(f"{path} belongs to {manifest.source}, night {manifest.night}")
        return manifest

    def last(self, source: str) -> Manifest | None:
        nights = self.nights(source)
        return self.manifest(source, nights[-1]) if nights else None

    def damaged(self, source: str, night: date) -> list[str]:
        """The files of a night that are missing or not what the manifest says."""
        folder = self.folder(source, night)
        try:
            tables = self.manifest(source, night).tables.values()
        except LandingError:
            return ["manifest.json"]
        return [
            table.file
            for table in tables
            if not (folder / table.file).is_file() or sha256_of(folder / table.file) != table.sha256
        ]

    def holes(self, source: str) -> dict[str, date]:
        """The tables that miss some of their changes, with the night that is gone.

        The nights after it went on from where it stopped, so what it brought is in none of them.
        Only a whole read makes up for it.
        """
        found: dict[str, date] = {}
        before = None
        for night in self.nights(source):
            manifest = self.manifest(source, night)
            if manifest.after is not None and manifest.after != before:
                found = dict.fromkeys(manifest.tables, manifest.after)
            read_by_changes = {
                name
                for name, table in manifest.tables.items()
                if table.mode == "changes" and name != CONTENTS
            }
            found = {name: gone for name, gone in found.items() if name in read_by_changes}
            before = night
        return found


class NightWriter:
    """Writes the files of one night into a folder nobody sees yet."""

    def __init__(self, folder: Path, source: str, night: date, last: Manifest | None) -> None:
        self._folder, self._source, self._night = folder, source, night
        self._after = last.night if last else None
        self._tables: dict[str, LandedTable] = {}

    def add(
        self, name: str, mode: Mode, rows: pa.RecordBatchReader, reason: str | None = None
    ) -> None:
        """Write one table, with the night in every row."""
        path = self._folder / f"{name}.parquet"
        schema = pa.schema([*rows.schema, pa.field("_night", pa.date32())])
        count = 0
        with pq.ParquetWriter(path, schema, compression="zstd") as writer:
            for batch in rows:
                night = pa.repeat(pa.scalar(self._night, pa.date32()), batch.num_rows)
                writer.write_batch(
                    pa.RecordBatch.from_arrays([*batch.columns, night], schema=schema)
                )
                count += batch.num_rows
        self._tables[name] = LandedTable(
            file=path.name, mode=mode, rows=count, sha256=sha256_of(path), reason=reason
        )

    def _add_contents(self) -> None:
        """The list of this night's tables as a table: SQL needs to know which were read whole."""
        entries = [
            {"table_name": name, "mode": table.mode, "row_count": table.rows}
            for name, table in self._tables.items()
        ]
        rows = pa.Table.from_pylist(entries, schema=CONTENTS_SCHEMA)
        self.add(CONTENTS, "changes", rows.to_reader())

    def finish(self, read_at: datetime, position: Position | None = None) -> Manifest:
        """Write the manifest, last of all."""
        self._add_contents()
        manifest = Manifest(
            source=self._source,
            night=self._night,
            after=self._after,
            read_at=read_at,
            position=position,
            tables=self._tables,
        )
        text = json.dumps(manifest.model_dump(mode="json"), indent=2, ensure_ascii=False)
        (self._folder / "manifest.json").write_text(text + "\n", encoding="utf-8")
        return manifest


def _tonight_or_landed(lake: Lake, source: str, night: date, clock: Clock) -> Manifest | None:
    """The manifest when this night is already landed. Refuses a night that is not tonight."""
    last = lake.last(source)
    if last is not None and night in lake.nights(source):
        return lake.manifest(source, night)
    now = tonight(clock.now())
    if night != now:
        raise WrongNight(
            f"night {night} cannot be landed: it is night {now}, and rows read now would be filed"
            f" under a night that had not seen them. Land {now}: it has every change since the last"
            " landed night."
        )
    if last is not None and night < last.night:
        raise LandingError(f"night {night} is before the last landed one, {last.night}")
    return None


def _with_op(rows: pa.RecordBatchReader) -> pa.RecordBatchReader:
    """Rows of a whole table, marked F: a row that is missing from them is gone."""
    schema = pa.schema([pa.field("_op", pa.string()), *rows.schema])

    def marked() -> Iterator[pa.RecordBatch]:
        for batch in rows:
            mark = pa.repeat(pa.scalar("F"), batch.num_rows)
            yield pa.RecordBatch.from_arrays([mark, *batch.columns], schema=schema)

    return pa.RecordBatchReader.from_batches(schema, marked())


def land_ax(ax: AxSource, tables: list[Table], lake: Lake, night: date, clock: Clock) -> Manifest:
    """Land AX for a night. Asking for a night that is already landed changes nothing."""
    with folder_lock(lake.root / "ax", wait_s=LANDING_TIMEOUT_S):
        landed = _tonight_or_landed(lake, "ax", night, clock)
        if landed is not None:
            return landed
        ax.check(tables)
        last, holes = lake.last("ax"), lake.holes("ax")
        read_at = clock.now()
        with ax.snapshot() as snapshot, new_folder(lake.folder("ax", night)) as folder:
            writer = NightWriter(folder, "ax", night, last)
            for table in tables:
                _land_table(snapshot, table, last, holes, writer)
            manifest = writer.finish(read_at, snapshot.position)
    log.info("ax, night %s: %d rows, version %d", night, manifest.rows, snapshot.position.version)
    return manifest


def _land_table(
    snapshot: AxSnapshot,
    table: Table,
    last: Manifest | None,
    holes: dict[str, date],
    writer: NightWriter,
) -> None:
    since = None if last is None or table.name not in last.tables else last.position
    if table.load == "full" or since is None:
        writer.add(table.name, "full", _with_op(snapshot.rows(table)))
        return
    try:
        if table.name in holes:
            raise ChangesLost(_is_gone(holes[table.name]))
        _require_all_changes(snapshot, table, since)
    except ChangesLost as error:
        # Only a whole read shows what is there now, and what is not there any more.
        log.warning("ax, %s: read whole, %s", table.name, error)
        writer.add(table.name, "full", _with_op(snapshot.rows(table)), reason=str(error))
    else:
        writer.add(table.name, "changes", snapshot.changes(table, since.version))


def _is_gone(night: date) -> str:
    return f"night {night} is gone from the lake"


def _require_all_changes(snapshot: AxSnapshot, table: Table, since: Position) -> None:
    """Raise ChangesLost when what changed since then would not be all of it."""
    now = snapshot.position
    if now.history != since.history or since.version > now.version:
        raise ChangesLost("the database was restored from a backup")
    kept_since = snapshot.kept_since(table)
    if since.version <= kept_since:
        raise ChangesLost(
            f"SQL Server remembers changes after {kept_since}, and {since.version} was landed last"
        )


def land_carrier(client: CarrierClient, lake: Lake, night: date, clock: Clock) -> Manifest:
    """Land the shipments that changed since the last landed night."""
    with folder_lock(lake.root / "carrier", wait_s=LANDING_TIMEOUT_S):
        landed = _tonight_or_landed(lake, "carrier", night, clock)
        if landed is not None:
            return landed
        last, gone = lake.last("carrier"), lake.holes("carrier").get("shipments")
        read_at = clock.now()
        mode: Mode = "full"
        since = CARRIER_STARTS
        if last is not None and gone is None:
            mode, since = "changes", last.read_at - CARRIER_OVERLAP
        rows = shipment_table(client.shipments(since)).to_reader()
        with new_folder(lake.folder("carrier", night)) as folder:
            writer = NightWriter(folder, "carrier", night, last)
            writer.add("shipments", mode, rows, reason=_is_gone(gone) if gone else None)
            manifest = writer.finish(read_at)
    log.info("carrier, night %s: %d shipments", night, manifest.rows)
    return manifest


def check_lake(lake: Lake, source: str) -> int:
    """Read every landed file again. Returns how many nights there are, or raises LandingError."""
    folders = lake.folders(source)
    strays = [name for name, night in folders.items() if night is None]
    if strays:
        raise LandingError(f"{source}: {', '.join(strays)} is no night, and would be read as one")
    nights = [night for night in folders.values() if night is not None]
    damaged = [f"night={night}/{file}" for night in nights for file in lake.damaged(source, night)]
    if damaged:
        more = len(damaged) - FILES_NAMED
        named = ", ".join(damaged[:FILES_NAMED]) + (f" and {more} more" if more > 0 else "")
        raise LandingError(f"{source}: missing or damaged: {named}")
    gone = sorted(set(lake.holes(source).values()))
    if gone:
        named = ", ".join(f"night={night}" for night in gone)
        raise LandingError(f"{source}: {named} is gone, and the nights after it went on from there")
    return len(nights)
