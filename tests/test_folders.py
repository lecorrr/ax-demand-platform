"""One process at a time writes to a folder, and what it makes is there complete or not at all."""

import subprocess
import sys
import time
from pathlib import Path

import pytest

from axdemand.errors import FolderError
from axdemand.folders import folder_lock, new_folder

HOLD_THE_LOCK = """
import sys, time
from pathlib import Path
from axdemand.folders import folder_lock
with folder_lock(Path(sys.argv[1]), wait_s=0):
    print("mine", flush=True)
    time.sleep(60)
"""


@pytest.fixture
def somebody_else(tmp_path: Path) -> "subprocess.Popen[str]":
    """Another process that writes to the folder, and says so before we look."""
    command = [sys.executable, "-c", HOLD_THE_LOCK, str(tmp_path)]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, text=True)  # noqa: S603
    assert process.stdout is not None
    assert process.stdout.readline() == "mine\n"
    return process


def test_a_second_writer_waits_and_gives_up(
    somebody_else: "subprocess.Popen[str]", tmp_path: Path
) -> None:
    begun = time.monotonic()
    try:
        with (
            pytest.raises(FolderError, match="another process is writing to"),
            folder_lock(tmp_path, wait_s=0.5),
        ):
            pytest.fail("two write at once")
        assert time.monotonic() - begun >= 0.5
    finally:
        somebody_else.kill()
        somebody_else.communicate()


def test_a_killed_process_keeps_nobody_out(
    somebody_else: "subprocess.Popen[str]", tmp_path: Path
) -> None:
    somebody_else.kill()
    somebody_else.communicate()
    with folder_lock(tmp_path, wait_s=0):
        pass


def test_a_folder_that_is_not_finished_is_not_there(tmp_path: Path) -> None:
    def fill(folder: Path) -> None:
        with new_folder(folder) as incoming:
            (incoming / "half.txt").write_text("half")
            assert not folder.exists()
            raise RuntimeError("the power went out")

    with pytest.raises(RuntimeError, match="the power went out"):
        fill(tmp_path / "night")
    assert list(tmp_path.iterdir()) == []


def test_what_a_killed_process_has_left_is_cleared_away(tmp_path: Path) -> None:
    left = tmp_path / ".incoming-night=1"
    left.mkdir()
    (left / "half.txt").write_text("half")
    with new_folder(tmp_path / "night=2") as incoming:
        assert [path.name for path in tmp_path.iterdir()] == [incoming.name]
    assert [path.name for path in tmp_path.iterdir()] == ["night=2"]


def test_a_finished_folder_is_never_replaced(tmp_path: Path) -> None:
    with new_folder(tmp_path / "night") as incoming:
        (incoming / "rows.txt").write_text("first")
    with (
        pytest.raises(FolderError, match="exists already, and it never changes"),
        new_folder(tmp_path / "night"),
    ):
        pytest.fail("a second time")
    assert (tmp_path / "night" / "rows.txt").read_text() == "first"
