"""Two computers land into one lake in Cloud Storage, and what ARCHITECTURE.md promises is checked.

    make drill-cloud                                 the stand-in for Cloud Storage
    make drill-cloud LAKE=gs://BUCKET ACCOUNT=...    Google's own, below drill/ in that bucket

Each computer is a folder here. AX is an invented chain that all of them read. A landing is killed
halfway, two are started at once, and one computer is lost with everything on its disk. At the end
the stock must be what there truly was.
"""

import argparse
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from axdemand.bucket import GoogleBucket

STAND_IN = f"http://127.0.0.1:{os.environ.get('STORAGE_PORT', '4443')}"
# The upload of a night is short. Now and then it is over before the power can fail.
TIMES = 5
STOCK = r"^stock: ([0-9,]+) of \1 item-days older than a week are right$"


@dataclass(frozen=True)
class Computer:
    """A data folder of its own, with a way to the common AX and to the lake."""

    data: Path
    lake: GoogleBucket
    account: str

    def start(self, *arguments: str) -> "subprocess.Popen[str]":
        environment = {
            **os.environ,
            "AXD_DATA_DIR": str(self.data),
            "AXD_LAKE": self.lake.address,
            "AXD_LAKE_ACCOUNT": self.account,
            "AXD_AX": "replay",
            "AXD_CLOCK": "simulated",
            "AXD_CARRIER_URL": "",
            "AXD_MLFLOW_TRACKING_URI": "",
            # The small chain is half a year old, too young for the usual year of history.
            "AXD_DAYS_BEFORE_FIRST_SNAPSHOT": "56",
        }
        return subprocess.Popen(
            [sys.executable, "-m", "axdemand.cli", *arguments],
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )

    def axd(self, *arguments: str) -> str:
        return said_by(self.start(*arguments))

    @property
    def nights(self) -> dict[str, bytes]:
        """Every landed file, by its path in the lake."""
        lake = self.data / "lake"
        return {str(p.relative_to(lake)): p.read_bytes() for p in lake.glob("*/night=*/*")}


def said_by(process: "subprocess.Popen[str]") -> str:
    said, _ = process.communicate()
    require(process.returncode == 0, said)
    return said


def require(holds: bool, otherwise: str) -> None:
    if not holds:
        print(f"FAILED\n{otherwise[-2000:]}")
        raise SystemExit(1)


@contextmanager
def expected(what: str) -> Iterator[None]:
    print(f"  {what} ... ", end="", flush=True)
    yield
    print("ok")


def a_folder_with_ax(place: Path, name: str, lake: GoogleBucket, account: str) -> Computer:
    """A computer that has nothing yet but the way to AX."""
    computer = Computer(place / name, lake, account)
    computer.data.mkdir()
    (computer.data / "sim").symlink_to(place / "ax")
    return computer


def the_power_fails(computer: Computer) -> bool:
    """Kill a landing on its way to the bucket. False if the whole night was there before that."""
    entries, files = len(computer.lake.listing("ax/log/")), len(computer.lake.listing("ax/night="))
    computer.axd("sim", "advance")
    landing = computer.start("night", "--job", "landing")
    while len(computer.lake.listing("ax/night=")) == files:
        require(landing.poll() is None, "the landing ended without a file in the bucket")
        time.sleep(0.005)
    with suppress(ProcessLookupError):
        os.killpg(landing.pid, signal.SIGKILL)
    landing.communicate()
    return len(computer.lake.listing("ax/log/")) == entries


def drill(place: Path, lake: GoogleBucket, account: str) -> None:
    builder = Computer(place / "builder", lake, account)
    builder.axd("sim", "build", "--size", "tiny")
    (builder.data / "sim").rename(place / "ax")
    first, second = (a_folder_with_ax(place, name, lake, account) for name in ("first", "second"))

    def nights_in_the_log() -> int:
        return len(lake.listing("ax/log/"))

    print("The first night")
    with expected("lands from the first computer"):
        first.axd("night", "--job", "landing")
        require(nights_in_the_log() == 1, "no manifest in the log")
    with expected("is on the second, which had nothing"):
        second.axd("night", "--job", "landing")
        require(second.nights == first.nights, "the two have different files")
        require(nights_in_the_log() == 1, "the night was landed twice")

    print("The power fails while a night is on its way to the bucket")
    with expected("some of its files are there, and nobody takes them for a night"):
        require(any(the_power_fails(first) for _ in range(TIMES)), f"{TIMES} nights were too quick")
        second.axd("verify")
    before = nights_in_the_log()
    with expected("the second computer lands it"):
        second.axd("night", "--job", "landing")
        require(nights_in_the_log() == before + 1, "the night is not in the log")
    with expected("the first is back, and has the same"):
        first.axd("night", "--job", "landing")
        require(second.nights == first.nights, "the two have different files")
        require(nights_in_the_log() == before + 1, "the night was landed twice")

    print("Both land the next night at the same moment")
    with expected("it is there once, and both have it"):
        first.axd("sim", "advance")
        for landing in [
            computer.start("night", "--job", "landing") for computer in (first, second)
        ]:
            said_by(landing)
        require(nights_in_the_log() == before + 2, "the night is not there once")
        require(second.nights == first.nights, "the two have different files")

    print("Both computers are lost with their disks")
    shutil.rmtree(first.data)
    shutil.rmtree(second.data)
    with expected("a new one fetches every night, lands the next, and builds the warehouse"):
        new = a_folder_with_ax(place, "new", lake, account)
        new.axd("sim", "advance")
        new.axd("night", "--job", "nightly")
        require(nights_in_the_log() == before + 3, "the night is not in the log")
    with expected("every file is as it was landed, here and in the bucket"):
        new.axd("verify")
    with expected("the stock of every day older than a week is what there was"):
        judged = new.axd("sim", "judge")
        require(re.search(STOCK, judged, re.MULTILINE) is not None, judged)
    print(next(line for line in judged.splitlines() if "older than a week are right" in line))


def in_the_stand_in() -> str:
    from google.api_core.exceptions import Conflict
    from google.cloud import storage

    os.environ["STORAGE_EMULATOR_HOST"] = STAND_IN
    with suppress(Conflict):
        storage.Client(project="axd-local").create_bucket("axd-lake")
    return "gs://axd-lake"


def main() -> None:
    parser = argparse.ArgumentParser(
        description="a lake in Cloud Storage and what can happen to it"
    )
    parser.add_argument("bucket", nargs="?", help="gs://BUCKET; without it, the stand-in")
    parser.add_argument("--account", default="", help="the service account to land as")
    arguments = parser.parse_args()
    bucket = arguments.bucket or in_the_stand_in()
    address = f"{bucket.rstrip('/')}/drill/{datetime.now(tz=UTC):%Y%m%d-%H%M%S}"
    where = "Cloud Storage" if arguments.bucket else "the stand-in for Cloud Storage"
    print(f"Everything goes to {address} in {where}. This takes about two minutes.")
    with TemporaryDirectory() as place:
        drill(Path(place), GoogleBucket(address, arguments.account), arguments.account)


if __name__ == "__main__":
    main()
