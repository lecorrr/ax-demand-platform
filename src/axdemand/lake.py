"""The lake: every landed night, a folder of Parquet files with a manifest for each.

    lake/ax/night=2026-12-01/INVENTTRANS.parquet ... manifest.json

A folder appears complete or not at all and never changes afterwards. Every night holds only what is
in no other, so the warehouse is right only if all of them are there and as they were written.
`check_lake` makes sure of it before each build.
"""

import shutil
from collections.abc import Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from axdemand.errors import LandingError
from axdemand.folders import folder_lock, new_folder, sha256_of
from axdemand.sources.ax import Position

Mode = Literal["full", "changes"]

SOURCES = ("ax", "carrier")
MANIFEST = "manifest.json"
# A second landing of the same night waits for the first, and then finds it done. Both wait for a
# build that reads the lake.
LANDING_TIMEOUT_S = 3600
# How many damaged files or nights a message names. A disk that fails damages all of them.
NAMED_AT_MOST = 10
# The list of a night's tables, which is a table itself.
CONTENTS = "landed_tables"


class LandedTable(BaseModel):
    """What a night's manifest says about one of its files."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # A name and no path: it may come from another machine, by way of a bucket.
    file: str = Field(pattern=r"^\w+\.parquet$")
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


def parse_manifest(content: bytes, where: str) -> Manifest:
    try:
        return Manifest.model_validate_json(content)
    except ValidationError as error:
        raise LandingError(f"{where}: not a readable manifest") from error


@dataclass(frozen=True)
class Lake:
    """The folder the landed nights are in."""

    root: Path

    @property
    def address(self) -> str:
        """Where the lake is, for a person."""
        return str(self.root)

    def refresh(self, source: str) -> None:
        """Take in what others have landed. Nobody else can reach a folder on this machine."""

    def lost(self, source: str) -> list[str]:
        """What of these nights is gone from where the lake is. It is here, so nothing can be."""
        return []

    def clear(self) -> None:
        """Delete every night, for an invented chain that takes the place of another."""
        shutil.rmtree(self.root, ignore_errors=True)

    @contextmanager
    def lock(self, *sources: str) -> Iterator[None]:
        """Let nobody else land from these sources meanwhile, or from any if none is named.

        A landing that has begun is waited for.
        """
        with ExitStack() as held:
            for source in sources or SOURCES:
                held.enter_context(folder_lock(self.root / source, wait_s=LANDING_TIMEOUT_S))
            yield

    @contextmanager
    def new_night(self, source: str, night: date) -> Iterator[Path]:
        """A folder to write a night into, which is in the lake when the block has ended well."""
        with new_folder(self.folder(source, night)) as folder:
            yield folder

    def folder(self, source: str, night: date) -> Path:
        return self.root / source / f"night={night.isoformat()}"

    def file(self, manifest: Manifest, table: str) -> Path:
        """The file of a table that a night holds."""
        return self.folder(manifest.source, manifest.night) / manifest.tables[table].file

    def address_of(self, manifest: Manifest, table: str) -> str:
        """Where that file is for a program that reads the lake without us."""
        return str(self.file(manifest, table))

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
            if night and (self.root / source / name / MANIFEST).is_file()
        ]

    def manifest(self, source: str, night: date) -> Manifest:
        path = self.folder(source, night) / MANIFEST
        try:
            content = path.read_bytes()
        except OSError as error:
            raise LandingError(f"{path}: not a readable manifest") from error
        manifest = parse_manifest(content, str(path))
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
            return [MANIFEST]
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


def in_short(names: Sequence[str]) -> str:
    """The first of many names, and how many more there are."""
    more = len(names) - NAMED_AT_MOST
    return ", ".join(names[:NAMED_AT_MOST]) + (f" and {more} more" if more > 0 else "")


def check_lake(lake: Lake, source: str) -> int:
    """Read every landed file again. Returns how many nights there are, or raises LandingError."""
    folders = lake.folders(source)
    strays = [name for name, night in folders.items() if night is None]
    if strays:
        raise LandingError(f"{source}: {', '.join(strays)} is no night, and would be read as one")
    nights = [night for night in folders.values() if night is not None]
    damaged = [f"night={night}/{file}" for night in nights for file in lake.damaged(source, night)]
    if damaged:
        raise LandingError(f"{source}: missing or damaged: {in_short(damaged)}")
    gone = sorted(set(lake.holes(source).values()))
    if gone:
        named = ", ".join(f"night={night}" for night in gone)
        raise LandingError(f"{source}: {named} is gone, and the nights after it went on from there")
    lost = lake.lost(source)
    if lost:
        raise LandingError(f"{source}: missing or changed in {lake.address}: {in_short(lost)}")
    return len(nights)
