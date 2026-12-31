"""The command line, run as `axd` runs: what it prints, and the exit code a cron job sees."""

import errno
import getpass
import os
import re
import shutil
import signal
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import duckdb
import pytest
from support import HISTORY_DAYS, Chain, project_file, service

from axdemand import cli, orchestration
from axdemand.bigquery import GoogleBigQuery
from axdemand.bucket import GoogleBucket
from axdemand.cloud_warehouse import Cost
from axdemand.compare import Comparison
from axdemand.contracts import COMPANY
from axdemand.errors import BigQueryError
from axdemand.lake import Lake
from axdemand.platform import Platform
from axdemand.sources.ax import SqlServerAx, SqlServerDatabase
from axdemand.warehouse import Finding

Axd = Callable[..., tuple[int, str]]
GARBAGE = b"this was a database once" * 1000


@pytest.fixture
def axd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Iterator[Axd]:
    """Run a command in a data folder of its own. Returns the exit code and what was printed."""
    ctrl_c = signal.getsignal(signal.SIGINT)
    monkeypatch.setenv("AXD_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("AXD_DAYS_BEFORE_FIRST_SNAPSHOT", str(HISTORY_DAYS))

    def run(*arguments: str) -> tuple[int, str]:
        monkeypatch.setattr(sys, "argv", ["axd", *arguments])
        code = cli.main()
        printed = capsys.readouterr()
        return code, printed.out + printed.err

    yield run
    signal.signal(signal.SIGINT, ctrl_c)


def test_a_chain_is_built_landed_and_looked_at(axd: Axd, tmp_path: Path) -> None:
    code, said = axd("status")
    assert (code, said) == (
        1,
        f"axd: no invented chain in {tmp_path}/data/sim: run `axd sim build`\n",
    )
    assert axd("sim", "build", "--size", "tiny") == (
        0,
        "built the tiny chain: first landing 2026-03-02, last night 2026-03-30\n",
    )
    assert "AX landed            never" in axd("status")[1]
    code, said = axd("night", "--job", "landing")
    assert (code, said) == (0, "landing, night of 2026-03-02\ndone\n"), said
    assert axd("sim", "advance") == (0, "it is the night of 2026-03-03\n")
    assert axd("night", "--job", "landing")[0] == 0
    code, said = axd("status")
    assert (code, "AX landed            2026-03-03" in said) == (0, True)
    assert "next forecast by     the planner's rule alone" in said
    assert axd("incidents", "list") == (0, "no open incidents\n")
    code, said = axd("verify")
    assert (code, "ax: 2 landed nights are as they were" in said) == (0, True)
    code, said = axd("sim", "build", "--size", "tiny")
    assert code == 1
    assert "holds lake of another chain" in said
    # What Compose runs at every start: the chain that is there stays as it is.
    assert axd("sim", "build", "--size", "demo", "--keep") == (
        0,
        "the tiny chain is there, at the night of 2026-03-03\n",
    )
    assert axd("sim", "build", "--size", "tiny", "--anew")[0] == 0
    assert "AX landed            never" in axd("status")[1]


def test_a_demo_that_was_cut_off_can_be_started_again(axd: Axd, chain: Chain) -> None:
    makefile = project_file("Makefile").read_text(encoding="utf-8")
    demo = re.findall(r"^demo:\n\tuv run axd (.+)$", makefile, re.MULTILINE)
    chain.land()
    assert axd(*demo[0].replace("--size demo", "--size tiny").split())[0] == 0
    assert "AX landed            never" in axd("status")[1]


def test_what_a_real_installation_has_landed_is_not_deleted_for_a_demo(
    axd: Axd, chain: Chain, monkeypatch: pytest.MonkeyPatch
) -> None:
    chain.land()
    monkeypatch.setenv("AXD_AX", "sqlserver")
    monkeypatch.setenv("AXD_AX_PASSWORD", "a-secret")
    monkeypatch.setenv("AXD_CLOCK", "system")
    monkeypatch.setenv("AXD_CARRIER_URL", "https://carrier.example/")
    code, said = axd("sim", "build", "--size", "tiny", "--anew")
    assert (code, said) == (1, "axd: only what was made from an invented chain is ever deleted\n")
    assert axd("verify")[0] == 0
    assert chain.platform.lake.nights("ax") == [chain.platform.night]


@pytest.mark.parametrize("command", [("load-sqlserver",), ("advance",), ("build", "--keep")])
def test_the_invented_chain_never_goes_into_a_real_ax(
    axd: Axd, chain: Chain, monkeypatch: pytest.MonkeyPatch, command: tuple[str, ...]
) -> None:
    monkeypatch.setenv("AXD_AX", "sqlserver")
    monkeypatch.setenv("AXD_AX_PASSWORD", "a-secret")
    monkeypatch.setenv("AXD_CLOCK", "system")
    monkeypatch.setenv("AXD_CARRIER_URL", "https://carrier.example/")
    before = chain.platform.world.state()
    code, said = axd("sim", *command)
    assert (code, said.splitlines()[-1]) == (
        1,
        "axd: AXD_CLOCK=system is for a real AX, and axd never writes into one",
    )
    assert chain.platform.world.state() == before


def test_the_stand_in_is_not_made_without_its_administrator(
    axd: Axd, chain: Chain, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AXD_AX", "sqlserver")
    monkeypatch.setenv("AXD_AX_PASSWORD", "a-secret")
    code, said = axd("sim", "load-sqlserver")
    assert (code, said) == (1, "axd: the chain's SQL Server needs AXD_SIM_SA_PASSWORD\n")


def test_a_night_that_never_ran_is_noticed_from_outside(axd: Axd, chain: Chain) -> None:
    """It left no incident, for nothing was there to write one. Only a question can find it."""
    assert axd("sim", "advance")[0] == 0
    assert axd("night", "--job", "nightly")[0] == 0
    code, said = axd("status", "--check")
    assert (code, "dataset published    never" in said) == (0, True), "not before the first Monday"
    assert axd("sim", "advance")[0] == 0
    assert axd("status")[0] == 0
    code, said = axd("status", "--check")
    assert (code, said.splitlines()[-1]) == (1, "late: AX landed, warehouse built")


def test_a_monday_that_was_slept_through_is_published_on_tuesday(axd: Axd, chain: Chain) -> None:
    chain.land_until(date(2026, 3, 8))
    for _ in ("monday", "tuesday"):
        assert axd("sim", "advance")[0] == 0
    assert axd("night")[0] == 0
    code, said = axd("status", "--check")
    assert (code, said.splitlines()[-1]) == (1, "late: dataset published, forecast published")
    assert axd("night", "--job", "publish")[0] == 0
    assert axd("status", "--check")[0] == 0
    # Nobody knew on that Monday what Sunday had been like: neither its sales nor its stock.
    features = chain.platform.dataset.folder_of(date(2026, 3, 9)) / "demand_features.parquet"
    most_days = f"select as_of, max(available_days_1w) from '{features}' group by 1 order by 1"
    found = duckdb.connect().execute(most_days).fetchall()
    assert found[-2:] == [(date(2026, 3, 2), 7), (date(2026, 3, 9), 6)]


def test_a_full_disk_is_said_in_one_line(
    axd: Axd, chain: Chain, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def full(*_: Any) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(Lake, "nights", full)
    code, said = axd("status")
    assert (code, said.splitlines()[-1]) == (
        1,
        f"axd: the disk of {tmp_path}/data is full. Make room and run this again: what is landed"
        " and published is whole",
    )


def test_a_landed_file_that_was_changed_is_found(axd: Axd, chain: Chain, tmp_path: Path) -> None:
    chain.land()
    assert axd("verify")[0] == 0
    file = tmp_path / "data" / "lake" / "ax" / "night=2026-03-02" / "INVENTSUM.parquet"
    file.write_bytes(file.read_bytes() + b" ")
    code, said = axd("verify")
    assert (code, "INVENTSUM" in said) == (1, True)


def test_a_night_with_wrong_data_fails_and_says_what_to_do(
    axd: Axd, chain: Chain, tmp_path: Path
) -> None:
    chain.land()
    chain.next_night("unknown-code")
    another = Finding("old_rule", True, False, "logistics", "carrier-down", 1, "it is late", [])
    chain.platform.incidents.record(chain.platform.night, [another])
    code, said = axd("night", "--job", "monday")
    assert code == 1
    assert "warehouse: axdemand.platform.ChecksFailed: critical checks failed: ledger_codes" in said
    # What to do stands under the incident it is about.
    assert (
        """
#1 CRITICAL old_rule (logistics), since 2026-03-03
  it is late
  what to do: docs/runbook.md#carrier-down
#2 CRITICAL ledger_codes_are_known (demand_data), since 2026-03-03
  1 row breaks this rule
  what to do: docs/runbook.md#unknown-code
"""
        in said
    )
    log = re.search(r"all that dbt said: (.*)", said)
    assert log is not None
    assert "ledger_codes_are_known" in Path(log[1]).read_text()
    assert not chain.platform.dataset.dates(), "nothing is published from data known to be wrong"
    assert (axd("status")[0], axd("status", "--check")[0]) == (0, 1)
    code, said = axd("incidents", "show", "2")
    assert code == 0
    assert re.search(r"^1 row breaks this rule\n  .*movement_code=2", said, re.MULTILINE)
    assert "2026-03-03 opened by pipeline: 1 row breaks this rule" in said
    assert axd(
        "incidents", "acknowledge", "2", "--note", "asked the AX team", "--who", "olena"
    ) == (0, "")
    assert "acknowledged by olena: asked the AX team" in axd("incidents", "show", "2")[1]
    assert axd("incidents", "resolve", "2", "--note", "code added", "--who", "olena") == (0, "")
    assert "ledger_codes_are_known" not in axd("incidents", "list")[1]
    assert "resolved 2026-03-03" in axd("incidents", "list", "--all")[1]


def test_what_was_built_can_be_explained_and_judged(axd: Axd, built: Chain, tmp_path: Path) -> None:
    built.copy_to(tmp_path / "data").platform.publish_dataset()
    code, said = axd("explain", "S001", "AUD-00011", "2026-03-10")
    assert (code, said.startswith("AUD-00011 in S001 on 2026-03-10: ")) == (0, True)
    assert axd("explain", "S001", "NO-SUCH", "2026-03-10")[0] == 1
    code, said = axd("sim", "judge")
    assert code == 0
    assert "stock: 5,413 of 5,413 item-days older than a week are right" in said
    assert "sales: 0 of 1,147 units older than a week are on a wrong day" in said


@pytest.mark.storage
def test_a_second_computer_goes_on_from_the_lake_in_the_bucket(
    axd: Axd, storage_stand_in: GoogleBucket, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bucket = storage_stand_in
    monkeypatch.setenv("AXD_LAKE", bucket.address)
    axd("sim", "build", "--size", "tiny")
    assert axd("night", "--job", "landing")[0] == 0
    assert f"lake                 {bucket.address}" in axd("status")[1]

    # The other one can reach the same AX, and that is all it has.
    shutil.copytree(tmp_path / "data" / "sim", tmp_path / "other" / "sim")
    monkeypatch.setenv("AXD_DATA_DIR", str(tmp_path / "other"))
    assert axd("night", "--job", "landing")[0] == 0
    assert len(bucket.listing("ax/log/")) == len(bucket.listing("carrier/log/")) == 1
    assert axd("verify")[0] == 0
    for source in ("ax", "carrier"):
        first, second = (
            Lake(tmp_path / name / "lake").manifest(source, date(2026, 3, 2))
            for name in ("data", "other")
        )
        assert first == second

    code, said = axd("sim", "build", "--anew", "--size", "tiny")
    assert (code, "holds the nights of another chain" in said) == (1, True)
    assert "AX landed            2026-03-02" in axd("status")[1]


@pytest.fixture
def in_bigquery(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {
        "AXD_WAREHOUSE": "bigquery",
        "AXD_BIGQUERY_PROJECT": "chain-lake",
        "AXD_LAKE": "gs://chain-lake",
    }.items():
        monkeypatch.setenv(name, value)


def test_what_a_night_in_bigquery_was_billed_is_said(
    axd: Axd, built: Chain, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, in_bigquery: None
) -> None:
    data = built.copy_to(tmp_path / "data").platform.settings.data_dir
    (data / "dbt" / "bigquery").mkdir(parents=True)
    cost = Cost(at_most=2_640_000_000, without_price=0, billed=2_510_000_000)
    (data / "dbt" / "bigquery" / "cost.json").write_text(cost.model_dump_json())
    monkeypatch.setattr(GoogleBigQuery, "has", Mock(return_value=True))
    code, said = axd("status")
    assert code == 0
    assert re.search(r"^warehouse built +not to its end", said, re.MULTILINE), "it is DuckDB's"
    billed = "2.5 GB billed, after dry runs said 2.6 at most; 10 are allowed"
    assert re.search(rf"^BigQuery +{billed}$", said, re.MULTILINE)
    monkeypatch.setattr(orchestration, "run_job", Mock(return_value=Mock(failures=())))
    code, said = axd("night")
    assert (code, f"\ndone\nBigQuery: {billed}\n" in said) == (0, True)

    monkeypatch.setattr(GoogleBigQuery, "has", Mock(side_effect=BigQueryError("no answer")))
    code, said = axd("status")
    assert code == 1
    assert re.search(r"^warehouse built +unknown: no answer$", said, re.MULTILINE)
    assert re.search(r"^AX landed +2026-03-30$", said, re.MULTILINE)


def test_two_warehouses_are_compared_row_by_row(
    axd: Axd, built: Chain, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, in_bigquery: None
) -> None:
    built.copy_to(tmp_path / "data")
    code, said = axd("compare")
    assert code == 1
    assert "not built of the last landed night, 2026-03-30: run `axd night` first" in said
    days = [("S001", day, 1.5) for day in range(4)]
    same = Comparison("dim_item", 1200, [], [])
    monkeypatch.setattr(Platform, "compare", lambda _: nullcontext([same]))
    code, said = axd("compare")
    assert code == 0
    assert said.splitlines()[1:] == [
        "dim_item: the same 1,200 rows",
        "1 of 1 tables have the same rows, 1,200 in DuckDB's",
    ]
    different = Comparison("fct_stock_daily", 1000, days, days[:1])
    monkeypatch.setattr(Platform, "compare", lambda _: nullcontext([same, different]))
    code, said = axd("compare")
    assert code == 1
    assert said.splitlines()[1:] == [
        "dim_item: the same 1,200 rows",
        "fct_stock_daily: 4 rows are only in DuckDB and 1 only in BigQuery",
        "  only in DuckDB: S001, 0, 1.5",
        "  only in DuckDB: S001, 1, 1.5",
        "  only in DuckDB: S001, 2, 1.5",
        "  only in BigQuery: S001, 0, 1.5",
        "1 of 2 tables have the same rows, 2,200 in DuckDB's",
    ]


# Two tables, and the first of them takes a minute to come over the network.
SLOW_COMPARISON = """
import sys, time
from contextlib import nullcontext
from types import SimpleNamespace
from axdemand import cli, compare
from axdemand.platform import Platform

def compared(here, there, table):
    time.sleep(60 if table == "first" else 0)
    return compare.Comparison(table, 1, [], [])

compare._compared = compared
model = {"resource_type": "model", "config": {"materialized": "table"}}
nodes = {name: {**model, "name": name} for name in ("first", "second")}
here = SimpleNamespace(manifest={"nodes": nodes})
Platform.compare = lambda _: nullcontext(compare.compare(here, None))
sys.argv = ["axd", "compare"]
sys.exit(cli.main())
"""


def test_a_table_that_is_known_is_named_at_once_and_ctrl_c_does_not_wait_for_the_rest() -> None:
    command = [sys.executable, "-c", SLOW_COMPARISON]
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as axd:  # noqa: S603
        assert axd.stdout is not None
        assert axd.stdout.readline().startswith("DuckDB makes the same tables first")
        assert axd.stdout.readline() == "second: the same 1 rows\n"
        axd.send_signal(signal.SIGINT)
        assert axd.wait(timeout=20) == -signal.SIGINT


def test_duckdb_is_not_compared_with_itself(axd: Axd, chain: Chain) -> None:
    code, said = axd("compare")
    assert code == 1
    assert said.endswith("\naxd: AXD_WAREHOUSE is duckdb, so there is nothing to compare it with\n")


def test_status_says_what_it_can_when_a_part_is_broken(
    axd: Axd, built: Chain, tmp_path: Path
) -> None:
    data = built.copy_to(tmp_path / "data").platform.settings.data_dir
    (data / "mlflow").mkdir(exist_ok=True)
    (data / "mlflow" / "mlflow.db").write_bytes(GARBAGE)
    code, said = axd("status")
    assert code == 1
    assert re.search(r"^AX landed +2026-03-30$", said, re.MULTILINE)
    assert re.search(r"^next forecast by +unknown: MLflow: .*not a database$", said, re.MULTILINE)
    assert "stock_is_not_negative" in said

    (data / "incidents.db").write_bytes(GARBAGE)
    code, said = axd("status")
    assert code == 1
    assert re.search(r"^warehouse built +unknown: the incident book .*", said, re.MULTILINE)
    assert re.search(r"^dataset published +never$", said, re.MULTILINE)
    assert re.search(r"^axd: the incident book .* cannot be used: ", said, re.MULTILINE)


def test_the_catalogue_is_up_to_date(axd: Axd, built: Chain, tmp_path: Path) -> None:
    built.copy_to(tmp_path / "data")
    assert axd("catalogue", "check") == (
        0,
        "every model keeps the rules, and the page and the contract are up to date\n",
    )


def test_the_model_in_use_can_be_changed_by_hand(axd: Axd, chain: Chain) -> None:
    chosen = "the planner's rule alone, chosen by planner"
    code, said = axd("model", "rule", "--who", "planner")
    assert (code, said) == (0, f"forecasts are made by {chosen}, until `axd model auto`\n")
    assert f"next forecast by     {chosen}\n" in axd("status")[1]
    code, said = axd("model", "use", "3")
    assert (code, said) == (1, "axd: there is no version 3 of demand-forecast\n")
    assert axd("model", "auto")[0] == 0
    assert "next forecast by     the planner's rule alone\n" in axd("status")[1]


def test_a_user_without_a_name_can_do_everything_and_signs_with_one(
    axd: Axd, chain: Chain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A container may run under any number, and /etc/passwd does not know all of them."""

    def nobody() -> str:
        raise OSError("No username set in the environment")

    monkeypatch.setattr(getpass, "getuser", nobody)
    assert axd("incidents", "list") == (0, "no open incidents\n")
    for command in (
        ("model", "rule"),
        ("incidents", "acknowledge", "1", "--note", "seen"),
        ("incidents", "resolve", "1", "--note", "done"),
    ):
        assert axd(*command) == (1, "axd: this user has no name here: say who it is with --who\n")
    assert axd("model", "rule", "--who", "planner")[0] == 0


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["sim", "advance", "--fault", "flood"],
        ["sim", "play", "--nights", "0"],
        ["explain", "S001", "AUD-00011", "yesterday"],
        ["incidents", "resolve", "1"],
    ],
)
def test_a_command_that_makes_no_sense_is_refused(axd: Axd, arguments: list[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        axd(*arguments)
    assert caught.value.code == 2


def test_who_stops_reading_gets_no_traceback(chain: Chain) -> None:
    """`axd status | head -1`, where nobody is there any more to print for."""
    settings = {"AXD_DATA_DIR": str(chain.platform.settings.data_dir)}
    read_end, write_end = os.pipe()
    os.close(read_end)
    done = subprocess.run(
        [sys.executable, "-m", "axdemand.cli", "status"],
        env={**os.environ, **settings},
        stdout=write_end,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    os.close(write_end)
    assert (done.returncode, done.stderr) == (cli.CLOSED_PIPE, "")


def test_a_wrong_setting_stops_every_command(axd: Axd, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AXD_CLOK", "system")
    assert axd("status") == (1, "axd: no such setting: AXD_CLOK. See .env.example\n")


@pytest.mark.sqlserver
def test_the_chain_in_a_real_sql_server_from_the_command_line(
    axd: Axd, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    address = service("AXD_TEST_SQLSERVER", "SQL Server")
    host, _, port = address.partition(":")
    worker = getattr(request.config, "workerinput", {}).get("workerid", "alone")
    for name, value in {
        "AXD_AX": "sqlserver",
        "AXD_AX_SERVER": host,
        "AXD_AX_PORT": port or "1433",
        "AXD_AX_DATABASE": f"AxCli_{worker}",
        "AXD_AX_USER": f"AxCli_{worker}_reader",
        "AXD_AX_PASSWORD": "Only-For-Tests-1",
        "AXD_AX_TRUST_CERTIFICATE": "true",
        "AXD_SIM_SA_PASSWORD": service("AXD_TEST_SQLSERVER_PASSWORD", "SQL Server"),
    }.items():
        monkeypatch.setenv(name, value)
    code, said = axd("sim", "build", "--size", "tiny")
    assert (code, f"AxCli_{worker} holds the chain as of 2026-03-02" in said) == (0, True), said
    code, said = axd("night", "--job", "landing")
    assert (code, said) == (0, "landing, night of 2026-03-02\ndone\n"), said
    assert axd("sim", "advance")[0] == 0
    assert axd("night", "--job", "landing") == (0, "landing, night of 2026-03-03\ndone\n")
    assert "AX landed            2026-03-03" in axd("status")[1]
    # A database that is there is left alone, and one that was lost is made anew, as of tonight.
    kept, loaded = "the tiny chain is there, at the night of 2026-03-03\n", "holds the chain as of"
    assert axd("sim", "build", "--keep") == (0, kept)
    administrator = SqlServerDatabase(
        host, int(port or 1433), "master", "sa", os.environ["AXD_SIM_SA_PASSWORD"], True
    )
    with SqlServerAx(administrator, COMPANY).connect() as connection:
        connection.setautocommit(value=True)
        connection.cursor().execute(
            f"alter database AxCli_{worker} set single_user with rollback immediate;"
            f" drop database AxCli_{worker}"
        )
    code, said = axd("sim", "build", "--keep")
    assert (code, f"{kept}AxCli_{worker} {loaded} 2026-03-03" in said) == (0, True), said
