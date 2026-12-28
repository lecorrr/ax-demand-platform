"""Files published for others to read, and what their manifests promise.

    published/forecast_dataset/v1/2026-11-02/demand_features.parquet ... manifest.json

A folder appears complete or not at all and never changes afterwards. The features of a snapshot are
a promise as well: whichever later folder they are read from, they are the same. Before publishing,
every snapshot is compared with what was published before, and a difference refuses the lot.
"""

import hashlib
import json
import logging
from dataclasses import dataclass, replace
from datetime import date, datetime
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
from pydantic import BaseModel, ConfigDict, ValidationError

from axdemand.catalogue import DatasetContract
from axdemand.errors import DatasetError
from axdemand.folders import folder_lock, new_folder, sha256_of
from axdemand.parquet import parquet_writer
from axdemand.warehouse import Warehouse

log = logging.getLogger(__name__)

PUBLISHING_TIMEOUT_S = 600

DATASET = "forecast_dataset"
FORECAST = "demand_forecast"


class PublishedTable(BaseModel):
    """One file of a published folder."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    file: str
    rows: int
    sha256: str
    columns: list[str]
    # For a table whose rows describe snapshots: a digest of each snapshot's rows in these columns.
    snapshots: dict[str, str] = {}


class PublishedManifest(BaseModel):
    """What a published folder holds, and what it was made from."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    version: int
    as_of: date
    published_at: datetime
    made_from: dict[str, str]
    tables: dict[str, PublishedTable]

    @property
    def digest(self) -> str:
        """One hash for the whole folder: the same for the same rows in the same files."""
        parts = sorted(f"{name}:{table.sha256}" for name, table in self.tables.items())
        return hashlib.sha256("\n".join(parts).encode()).hexdigest()


@dataclass(frozen=True)
class Provenance:
    """When something is published, and where its numbers come from."""

    published_at: datetime
    # How far AX was read, which model made a forecast, with which code.
    made_from: dict[str, str]


@dataclass(frozen=True)
class PublishedDataset:
    """The published folders of one name and version."""

    root: Path
    name: str
    version: int

    @property
    def folder(self) -> Path:
        return self.root / self.name / f"v{self.version}"

    def folder_of(self, as_of: date) -> Path:
        """A plain date. DuckDB would take `as_of=...` for a column, in place of the file's own."""
        return self.folder / as_of.isoformat()

    def dates(self) -> list[date]:
        """What has been published, oldest first."""
        found = self.folder.glob("????-??-??/manifest.json")
        return sorted(date.fromisoformat(path.parent.name) for path in found)

    def newest(self) -> date:
        """The last date that was published."""
        dates = self.dates()
        if not dates:
            raise DatasetError(f"no {self.name} has been published yet")
        return dates[-1]

    def manifest(self, as_of: date) -> PublishedManifest:
        path = self.folder_of(as_of) / "manifest.json"
        try:
            return PublishedManifest.model_validate_json(path.read_bytes())
        except FileNotFoundError as error:
            raise DatasetError(f"{self.name} as of {as_of} has not been published") from error
        except (OSError, ValidationError) as error:
            raise DatasetError(f"{path}: not a readable manifest") from error

    def read(self, as_of: date, table: str) -> pa.Table:
        """One table of a published folder, checked against its manifest first."""
        entry = self.manifest(as_of).tables.get(table)
        if entry is None:
            raise DatasetError(f"{self.name} as of {as_of} has no table {table}")
        path = self.folder_of(as_of) / entry.file
        if not path.is_file() or sha256_of(path) != entry.sha256:
            raise DatasetError(f"{path} is not the file that was published")
        return pq.read_table(path, partitioning=None)

    def publish(
        self,
        as_of: date,
        tables: dict[str, pa.Table],
        provenance: Provenance,
        snapshots: dict[str, dict[str, str]] | None = None,
    ) -> PublishedManifest:
        """Write a folder and put it in its place. A date that is published stays as it is."""
        with folder_lock(self.folder, wait_s=PUBLISHING_TIMEOUT_S):
            if as_of in self.dates():
                return self.manifest(as_of)
            return self._write(as_of, tables, provenance, snapshots or {})

    def _write(
        self,
        as_of: date,
        tables: dict[str, pa.Table],
        provenance: Provenance,
        snapshots: dict[str, dict[str, str]],
    ) -> PublishedManifest:
        with new_folder(self.folder_of(as_of)) as folder:
            entries = {}
            for name, table in tables.items():
                path = folder / f"{name}.parquet"
                with parquet_writer(path, table.schema) as writer:
                    writer.write_table(table)
                entries[name] = PublishedTable(
                    file=path.name,
                    rows=table.num_rows,
                    sha256=sha256_of(path),
                    columns=table.column_names,
                    snapshots=snapshots.get(name, {}),
                )
            manifest = PublishedManifest(
                name=self.name,
                version=self.version,
                as_of=as_of,
                published_at=provenance.published_at,
                made_from=provenance.made_from,
                tables=entries,
            )
            text = json.dumps(manifest.model_dump(mode="json"), indent=2, ensure_ascii=False)
            (folder / "manifest.json").write_text(text + "\n", encoding="utf-8")
        log.info("published %s v%d as of %s", self.name, self.version, as_of)
        return manifest


def publish_forecast_dataset(
    warehouse: Warehouse, contract: DatasetContract, root: Path, provenance: Provenance
) -> PublishedManifest:
    """Publish what the warehouse knows as the dataset of its newest snapshot."""
    published = PublishedDataset(root, DATASET, contract.version)
    with warehouse.read(*contract.tables) as connection:
        as_of = _newest_snapshot(connection)
        if as_of in published.dates():
            return published.manifest(as_of)
        _require_unchanged(connection, published)
        snapshots = {
            name: _snapshot_digests(connection, name, list(columns))
            for name, columns in contract.tables.items()
            if "as_of" in columns
        }
        tables = {
            name: connection.sql(_ordered(name, columns)).to_arrow_table()
            for name, columns in contract.tables.items()
        }
    empty = sorted(name for name, table in tables.items() if not table.num_rows)
    if empty:
        raise DatasetError(f"nothing to publish in {', '.join(empty)}")
    return published.publish(as_of, tables, provenance, snapshots)


def _newest_snapshot(connection: duckdb.DuckDBPyConnection) -> date:
    row = connection.execute("select max(as_of) from demand_features").fetchone()
    if row is None or row[0] is None:
        raise DatasetError(
            "there is no snapshot yet: features need more history"
            " (AXD_DAYS_BEFORE_FIRST_SNAPSHOT) behind the first one"
        )
    found: date = row[0]
    return found


def _ordered(table: str, columns: dict[str, str]) -> str:
    """The table in a fixed order, so that the same rows always make the same file."""
    names = ", ".join(columns)
    # Names come from the agreed contract, which is part of this repository.
    return f"select {names} from {table} order by all"  # noqa: S608


def _snapshot_digests(
    connection: duckdb.DuckDBPyConnection, table: str, columns: list[str]
) -> dict[str, str]:
    """One digest of the rows of each snapshot, whatever order they are stored in."""
    row_text = ", ".join(f"coalesce(cast({name} as varchar), '')" for name in columns)
    rows = connection.execute(
        f"""
        select as_of, md5(string_agg(digest, '' order by digest))
        from (select as_of, md5(concat_ws('|', {row_text})) as digest from {table})
        group by as_of
        order by as_of
        """  # noqa: S608
    ).fetchall()
    return {as_of.isoformat(): digest for as_of, digest in rows}


def _require_unchanged(connection: duckdb.DuckDBPyConnection, published: PublishedDataset) -> None:
    """Refuse when a snapshot is not what somebody has already trained on.

    It is compared in the columns it was published with, so a new column changes nothing.
    """
    dates = published.dates()
    if not dates:
        return
    changed = []
    for name, table in published.manifest(dates[-1]).tables.items():
        if table.snapshots:
            digests = _snapshot_digests(connection, name, table.columns)
            changed += [
                f"{name} of {as_of}"
                for as_of, digest in table.snapshots.items()
                if digests.get(as_of) != digest
            ]
    if changed:
        raise DatasetError(
            f"{len(changed)} published snapshots would change: {', '.join(changed[:5])}. A model"
            " trained on them could not be explained any more. Find out why; if a definition was"
            " changed on purpose, publish a new version (docs/changing-models.md)."
        )


def check_published(dataset: PublishedDataset) -> int:
    """Read every published file of a dataset again, of its earlier versions too, and count them."""
    count = 0
    for number in range(1, dataset.version + 1):
        version = replace(dataset, version=number)
        for as_of in version.dates():
            for table in version.manifest(as_of).tables:
                version.read(as_of, table)
                count += 1
    return count
