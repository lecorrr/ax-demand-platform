"""Folders that appear complete or not at all: landed nights and published datasets."""

import fcntl
import hashlib
import os
import shutil
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO

from axdemand.errors import FolderError


@contextmanager
def new_folder(target: Path) -> Iterator[Path]:
    """A folder to fill, moved to `target` when the block ends without an error.

    Until then nobody sees anything of it, and a folder that exists is never replaced. Whoever calls
    this holds the lock of the folder around it, and has looked under the lock what is there.
    """
    if target.exists():
        raise FolderError(f"{target} exists already, and it never changes")
    # What processes that were killed have left behind. Nobody has read it.
    for left in target.parent.glob(".incoming-*"):
        shutil.rmtree(left)
    incoming = target.with_name(f".incoming-{target.name}")
    incoming.mkdir()
    try:
        yield incoming
        for path in [*incoming.iterdir(), incoming]:
            flush(path)
        incoming.rename(target)
        flush(target.parent)
    finally:
        shutil.rmtree(incoming, ignore_errors=True)


def write_whole(path: Path, text: str) -> None:
    """Write a file that is there with all of its text or, after a crash, still as it was."""
    incoming = path.with_name(f".incoming-{path.name}")
    incoming.write_text(text, encoding="utf-8")
    flush(incoming)
    incoming.replace(path)
    flush(path.parent)


@contextmanager
def folder_lock(folder: Path, wait_s: float) -> Iterator[None]:
    """Be the only one who writes here, or raise FolderError if somebody else takes too long.

    The system lets go of the lock when the process ends, however it ends.
    """
    folder.mkdir(parents=True, exist_ok=True)
    give_up_at = time.monotonic() + wait_s
    with (folder / ".lock").open("w") as file:
        while not _try_lock(file):
            if time.monotonic() >= give_up_at:
                raise FolderError(f"another process is writing to {folder}")
            time.sleep(0.2)
        yield


def _try_lock(file: IO[str]) -> bool:
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def flush(path: Path) -> None:
    """Make sure a power cut does not leave an empty file under a final name."""
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def sha256_of(path: Path) -> str:
    """The hash manifests know a file by."""
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()
