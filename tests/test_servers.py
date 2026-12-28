"""The two servers that `axd` starts: the invented carrier, and the web pages of Dagster."""

import contextlib
import os
import re
import socket
import subprocess
import sys
import time
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from support import Chain

from axdemand.sources.carrier import CarrierClient

LONG_AGO = datetime(2000, 1, 1, tzinfo=UTC)


def test_the_invented_carrier_answers_over_http(chain: Chain) -> None:
    """The stand-in in a process of its own, asked by the client a real carrier is asked with."""
    chain.land()
    command = [sys.executable, "-m", "axdemand.cli", "sim", "carrier", "--port", "0"]
    environment = {"AXD_DATA_DIR": str(chain.platform.settings.data_dir), "PYTHONUNBUFFERED": "1"}
    server = subprocess.Popen(command, stdout=subprocess.PIPE, text=True, env=environment)  # noqa: S603
    try:
        assert server.stdout is not None
        address = re.search(r"http://127\.0\.0\.1:\d+", server.stdout.readline())
        assert address is not None
        over_http = CarrierClient(address[0]).shipments(LONG_AGO)
        assert len(over_http) > 0
        assert over_http == chain.platform.carrier.shipments(LONG_AGO)
    finally:
        server.kill()
        server.communicate()


def test_the_web_pages_know_the_jobs_and_stop_when_asked(chain: Chain) -> None:
    """Dagster as `axd web` starts it, asked as its page asks."""
    port = _free_port()
    command = [sys.executable, "-m", "axdemand.cli", "web", "--port", str(port)]
    settings = {"AXD_DATA_DIR": str(chain.platform.settings.data_dir)}
    server = subprocess.Popen(command, env={**os.environ, **settings})  # noqa: S603
    try:
        found = _ask(
            server,
            port,
            "{ repositoriesOrError { ... on RepositoryConnection { nodes {"
            " jobs { name } schedules { name scheduleState { status } } } } } }",
        )
        (repository,) = found["repositoriesOrError"]["nodes"]
        jobs = {job["name"] for job in repository["jobs"]}
        assert {"nightly", "monday", "landing", "publish"} <= jobs
        # The invented chain has its own calendar, so nothing starts by itself.
        states = {one["name"]: one["scheduleState"]["status"] for one in repository["schedules"]}
        assert states == {"nightly_at_five": "STOPPED", "monday_at_five": "STOPPED"}
        server.terminate()
        assert server.wait(timeout=30) == 0
    finally:
        server.kill()
        server.wait()


def _free_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as one:
        return int(one.getsockname()[1])


def _ask(server: "subprocess.Popen[bytes]", port: int, query: str) -> Any:
    """What Dagster's web server says, once it is up."""
    with httpx.Client(trust_env=False, timeout=30) as http:
        for _ in range(90):
            assert server.poll() is None, "the web server has stopped by itself"
            with contextlib.suppress(httpx.TransportError):
                answer = http.post(f"http://127.0.0.1:{port}/graphql", json={"query": query})
                return answer.raise_for_status().json()["data"]
            time.sleep(1)
    pytest.fail("the web server was not up after 90 s")
