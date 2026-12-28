"""The lake in a bucket. The folder on this machine is a copy of it, and dbt reads the copy.

    gs://BUCKET/ax/night=2026-12-01/INVENTTRANS-5f0c....parquet    a file, named by what is in it
    gs://BUCKET/ax/log/00007.json                                  the manifest of the seventh night

A bucket has no folders that could get their name once they are complete. So the files go first, and
nobody looks for them until the manifest has taken the next number in the log. A number is taken
once: if two machines went on from the same night, one of them gets the next number, and the other
starts again from there.

What a landing that was cut off has left behind is in no manifest, so nobody reads it.
"""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from axdemand.bucket import Bucket, md5_of
from axdemand.errors import LandingError, NameTaken, NightTaken
from axdemand.folders import sha256_of
from axdemand.lake import MANIFEST, Lake, Manifest, in_short, parse_manifest

# How many files are on their way at a time. A small one mostly waits for the answer.
TRANSFERS = 8


@dataclass(frozen=True)
class CloudLake(Lake):
    """The lake in a bucket, with a copy in `root`."""

    bucket: Bucket

    @property
    def address(self) -> str:
        return self.bucket.address

    def refresh(self, source: str) -> None:
        """Make the copy and the bucket the same. Whoever calls this holds the lock of the copy.

        The copy may be behind: other machines have landed since. It may also be ahead, with nights
        from before there was a bucket. Anything else is two lakes, and which one is right is for
        a person to say.
        """
        log = self._log(source)
        here = {name: self._md5_of_manifest(source, name) for name in self.folders(source)}
        unknown = [name for name, md5 in here.items() if md5 not in log.values()]
        if unknown and list(here.values())[: len(log)] != list(log.values()):
            raise LandingError(
                f"{source}: {self.address} has other nights than {in_short(unknown)} in"
                f" {self.root / source}. If the bucket is right, delete them here, and what is"
                " missing is fetched again."
            )
        for entry, md5 in log.items():
            if md5 not in here.values():
                self._fetch(source, entry)
        for number, name in enumerate(unknown, start=len(log) + 1):
            self._send_old(source, name, number)

    @contextmanager
    def new_night(self, source: str, night: date) -> Iterator[Path]:
        """As in a folder, but the night is in the lake as soon as the bucket has it.

        Raises NightTaken when another machine has landed since the copy was refreshed.
        """
        number = len(self.nights(source)) + 1
        with super().new_night(source, night) as folder:
            yield folder
            self._send(source, folder, number)

    def lost(self, source: str) -> list[str]:
        there = self.bucket.listing(f"{source}/")
        return [
            name
            for number, night in enumerate(self.nights(source), start=1)
            for name, path in self._objects(source, self.folder(source, night), number).items()
            if there.get(name) != md5_of(path)
        ]

    def clear(self) -> None:
        if self.bucket.listing(""):
            raise LandingError(
                f"{self.address} holds the nights of another chain, and nothing is ever deleted"
                " there. Choose another path in AXD_LAKE."
            )
        super().clear()

    def address_of(self, manifest: Manifest, table: str) -> str:
        return f"{self.address}/{_name_of(manifest, table)}"

    # Between the bucket and a folder -----------------------------------------------------------

    def _log(self, source: str) -> dict[str, str]:
        """The manifests in the order they were landed in, each with its MD5."""
        log = self.bucket.listing(f"{source}/log/")
        for number, entry in enumerate(log, start=1):
            if entry != _entry(source, number):
                raise LandingError(
                    f"{self.address}/{_entry(source, number)} is gone, and the nights after it"
                    " went on from there"
                )
        return log

    def _md5_of_manifest(self, source: str, name: str) -> str:
        path = self.root / source / name / MANIFEST
        return md5_of(path) if path.is_file() else ""

    def _objects(self, source: str, folder: Path, number: int) -> dict[str, Path]:
        """The files of a night by the names they have in the bucket, the manifest last."""
        path = folder / MANIFEST
        files = _files(parse_manifest(path.read_bytes(), str(path)), folder)
        return {**files, _entry(source, number): path}

    def _send(self, source: str, folder: Path, number: int) -> None:
        *files, (entry, manifest) = self._objects(source, folder, number).items()
        with ThreadPoolExecutor(TRANSFERS) as pool:
            list(pool.map(lambda file: self.bucket.create(*file), files))
        try:
            self.bucket.create(entry, manifest)
        except NameTaken as error:
            raise NightTaken(f"{source}: another machine has landed meanwhile: {error}") from error

    def _send_old(self, source: str, name: str, number: int) -> None:
        """Send a night that was landed before there was a bucket, if it is still as it was."""
        night = self.folders(source)[name]
        damaged = [MANIFEST] if night is None else self.damaged(source, night)
        if damaged:
            raise LandingError(f"{source}: {name} is damaged, and is not sent: {in_short(damaged)}")
        self._send(source, self.root / source / name, number)

    def _fetch(self, source: str, entry: str) -> None:
        content = self.bucket.read(entry)
        manifest = parse_manifest(content, f"{self.address}/{entry}")
        with super().new_night(source, manifest.night) as folder:
            files = _files(manifest, folder)
            with ThreadPoolExecutor(TRANSFERS) as pool:
                list(pool.map(self.bucket.fetch, files, files.values()))
            damaged = [
                name
                for (name, path), table in zip(files.items(), manifest.tables.values(), strict=True)
                if sha256_of(path) != table.sha256
            ]
            if damaged:
                raise LandingError(f"{self.address}: damaged: {in_short(damaged)}")
            (folder / MANIFEST).write_bytes(content)


def _entry(source: str, number: int) -> str:
    return f"{source}/log/{number:05}.json"


def _name_of(manifest: Manifest, table: str) -> str:
    """The name a file has in the bucket."""
    night = f"{manifest.source}/night={manifest.night.isoformat()}"
    return f"{night}/{table}-{manifest.tables[table].sha256[:16]}.parquet"


def _files(manifest: Manifest, folder: Path) -> dict[str, Path]:
    """The files of a night by the names they have in the bucket."""
    return {
        _name_of(manifest, name): folder / table.file for name, table in manifest.tables.items()
    }
