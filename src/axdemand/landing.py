"""Landing: one night's rows of a source, written to the lake as one folder.

The folder's manifest says how far the source was read, and that is where the next night goes on.
There is no other record of the position, so the two cannot disagree.
"""

import json
import logging
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from axdemand.contracts import Table
from axdemand.errors import ChangesLost, LandingError, NightTaken, WrongNight
from axdemand.folders import sha256_of
from axdemand.lake import CONTENTS, MANIFEST, Lake, LandedTable, Manifest, Mode
from axdemand.nights import Clock, tonight
from axdemand.sources.ax import AxSnapshot, AxSource, Position
from axdemand.sources.carrier import CarrierClient, shipment_table

log = logging.getLogger(__name__)

# Asked for again each night. The carrier's clock may be behind ours, or in another time zone than
# it says, and a change missed for that reason would stay unknown until the shipment's next one.
CARRIER_OVERLAP = timedelta(days=1)
CARRIER_STARTS = datetime(2020, 1, 1, tzinfo=UTC)

# Another machine may be faster once. Whoever loses three times in a row should be looked at.
TRIES = 3

CONTENTS_SCHEMA = pa.schema(
    [("table_name", pa.string()), ("mode", pa.string()), ("row_count", pa.int64())]
)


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
        (self._folder / MANIFEST).write_text(text + "\n", encoding="utf-8")
        return manifest


def _tonight_or_landed(lake: Lake, source: str, night: date, clock: Clock) -> Manifest | None:
    """The manifest when this night is already landed. Refuses a night that is not tonight."""
    last = lake.last(source)
    if last is not None and night in lake.nights(source):
        return lake.manifest(source, night)
    _require_tonight(night, clock)
    if last is not None and night < last.night:
        raise LandingError(f"night {night} is before the last landed one, {last.night}")
    return None


def _require_tonight(night: date, clock: Clock) -> None:
    """Raise WrongNight when what is read now belongs to another night."""
    now = tonight(clock.now())
    if night != now:
        raise WrongNight(
            f"night {night} cannot be landed: it is night {now}, and rows read now would be filed"
            f" under a night that had not seen them. Land {now}: it has every change since the last"
            " landed night."
        )


def _with_op(rows: pa.RecordBatchReader) -> pa.RecordBatchReader:
    """Rows of a whole table, marked F: a row that is missing from them is gone."""
    schema = pa.schema([pa.field("_op", pa.string()), *rows.schema])

    def marked() -> Iterator[pa.RecordBatch]:
        for batch in rows:
            mark = pa.repeat(pa.scalar("F"), batch.num_rows)
            yield pa.RecordBatch.from_arrays([mark, *batch.columns], schema=schema)

    return pa.RecordBatchReader.from_batches(schema, marked())


def _land(
    lake: Lake, source: str, night: date, clock: Clock, read: Callable[[NightWriter], Manifest]
) -> Manifest:
    """Land a night, unless somebody has. Asking for one that is already landed changes nothing."""
    overtaken = 0
    with lake.lock(source):
        while True:
            lake.refresh(source)
            landed = _tonight_or_landed(lake, source, night, clock)
            if landed is not None:
                return landed
            try:
                with lake.new_night(source, night) as folder:
                    manifest = read(NightWriter(folder, source, night, lake.last(source)))
            except NightTaken as error:
                # What was read went on from a night that is no longer the last one.
                log.warning("%s", error)
                overtaken += 1
                if overtaken == TRIES:
                    raise
            else:
                log.info("%s, night %s: %d rows", source, night, manifest.rows)
                return manifest


def land_ax(ax: AxSource, tables: list[Table], lake: Lake, night: date, clock: Clock) -> Manifest:
    """Land AX for a night: what changed since the last landed one."""

    def read(writer: NightWriter) -> Manifest:
        ax.check(tables)
        last, holes = lake.last("ax"), lake.holes("ax")
        read_at = clock.now()
        with ax.snapshot() as snapshot:
            # Again: AX may have taken long to answer, or this computer was asleep.
            _require_tonight(night, clock)
            for table in tables:
                _land_table(snapshot, table, last, holes, writer)
        return writer.finish(read_at, snapshot.position)

    return _land(lake, "ax", night, clock, read)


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

    def read(writer: NightWriter) -> Manifest:
        last, gone = lake.last("carrier"), lake.holes("carrier").get("shipments")
        read_at = clock.now()
        mode: Mode = "full"
        since = CARRIER_STARTS
        if last is not None and gone is None:
            mode, since = "changes", last.read_at - CARRIER_OVERLAP
        rows = shipment_table(client.shipments(since)).to_reader()
        _require_tonight(night, clock)
        writer.add("shipments", mode, rows, reason=_is_gone(gone) if gone else None)
        return writer.finish(read_at)

    return _land(lake, "carrier", night, clock, read)
