"""Files published for others to read, and what their manifests promise.

    published/forecast_dataset/v1/2026-11-02/demand_features.parquet ... manifest.json

A folder appears complete or not at all and never changes afterwards.
"""

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from pydantic import BaseModel, ConfigDict, ValidationError

from axdemand.errors import DatasetError
from axdemand.folders import folder_lock, new_folder, sha256_of

log = logging.getLogger(__name__)

PUBLISHING_TIMEOUT_S = 600


class PublishedTable(BaseModel):
    """One file of a published folder."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    file: str
    rows: int
    sha256: str
    columns: list[str]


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
        self, as_of: date, tables: dict[str, pa.Table], provenance: Provenance
    ) -> PublishedManifest:
        """Write a folder and put it in its place. A date that is published stays as it is."""
        with folder_lock(self.folder, wait_s=PUBLISHING_TIMEOUT_S):
            if as_of in self.dates():
                return self.manifest(as_of)
            return self._write(as_of, tables, provenance)

    def _write(
        self, as_of: date, tables: dict[str, pa.Table], provenance: Provenance
    ) -> PublishedManifest:
        with new_folder(self.folder_of(as_of)) as folder:
            entries = {}
            for name, table in tables.items():
                path = folder / f"{name}.parquet"
                pq.write_table(table, path, compression="zstd")
                entries[name] = PublishedTable(
                    file=path.name,
                    rows=table.num_rows,
                    sha256=sha256_of(path),
                    columns=table.column_names,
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


def check_published(dataset: PublishedDataset) -> int:
    """Read every published file of a dataset again. Returns how many there are."""
    count = 0
    for as_of in dataset.dates():
        for table in dataset.manifest(as_of).tables:
            dataset.read(as_of, table)
            count += 1
    return count
