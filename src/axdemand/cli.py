"""The command line, `axd`. It reads arguments and prints; the work is done elsewhere."""

import argparse
import errno
import getpass
import logging
import os
import signal
import sys
from collections.abc import Callable
from datetime import date
from importlib.metadata import version
from typing import TYPE_CHECKING

from axdemand.catalogue import check_catalogue, write_catalogue
from axdemand.config import load_settings
from axdemand.datasets import check_published
from axdemand.errors import AxDemandError
from axdemand.lake import SOURCES, check_lake
from axdemand.nights import ONE_DAY
from axdemand.platform import Platform
from axdemand.quality import Incident

if TYPE_CHECKING:
    from axdemand.orchestration import Run  # Dagster takes seconds to import

Arguments = argparse.Namespace
Command = Callable[[Platform, Arguments], int]

# What a shell reports of a program that nobody listens to any more.
CLOSED_PIPE = 141
# Of the rows that two warehouses do not share.
ROWS_SHOWN = 3
# Whoever reads the warehouse does not wait for a whole build.
READER_WAITS_S = 10


# The invented chain ----------------------------------------------------------------------------


def sim_build(platform: Platform, arguments: Arguments) -> int:
    from axdemand.simulator.world import build_world

    if arguments.keep and platform.world.is_built:
        print(f"the {platform.world.state().size} chain is there, at the night of {platform.night}")
        return _load_if_missing(platform, arguments)
    taken = [path for path in ("lake", "published") if (platform.settings.data_dir / path).exists()]
    if taken and not arguments.anew:
        raise AxDemandError(
            f"{platform.settings.data_dir} holds {' and '.join(taken)} of another chain. Choose"
            " another AXD_DATA_DIR, or pass --anew to delete what was landed and published."
        )
    platform.reset()
    state = build_world(platform.world.folder, arguments.size, arguments.seed).state()
    print(f"built the {state.size} chain: first landing {state.go_live}, last night {state.ends}")
    # Where AX is a SQL Server, that is where the chain lives.
    return 0 if platform.stand_in() is None else sim_load_sqlserver(platform, arguments)


def _load_if_missing(platform: Platform, arguments: Arguments) -> int:
    """Bring the chain into its SQL Server if it is not there.

    There it may be one night ahead: the process that let the night pass was killed before the
    chain had heard of it, and `axd sim advance` goes on from that.
    """
    stand_in = platform.stand_in()
    if stand_in is None or stand_in.night() in {platform.night, platform.night + ONE_DAY}:
        return 0
    return sim_load_sqlserver(platform, arguments)


def sim_advance(platform: Platform, arguments: Arguments) -> int:
    from axdemand.simulator.faults import begin_next_night

    happened = begin_next_night(platform.world, arguments.fault, platform.stand_in())
    print(f"it is the night of {platform.night}" + (f": {happened}" if happened else ""))
    return 0


def sim_play(platform: Platform, arguments: Arguments) -> int:
    from axdemand.play import play

    code = 0
    for night, run in play(platform, arguments.nights, build_nightly=arguments.build_nightly):
        print(f"{night} {'done' if run.succeeded else 'FAILED'}", flush=True)
        if not run.succeeded:
            code = _failed(platform, run)
    return code


def sim_load_sqlserver(platform: Platform, _: Arguments) -> int:
    stand_in = platform.stand_in()
    if stand_in is None:
        raise AxDemandError("set AXD_AX=sqlserver and where the server is, see .env.example")
    settings = platform.settings
    stand_in.build(settings.ax_user, settings.ax_password.get_secret_value())
    print(f"{settings.ax_database} holds the chain as of {platform.night}, for {settings.ax_user}")
    return 0


def sim_carrier(platform: Platform, arguments: Arguments) -> int:
    from axdemand.simulator.carrier_api import CarrierStandIn

    with CarrierStandIn(platform.world, platform.clock).server(
        arguments.host, arguments.port
    ) as server:
        print(f"the invented carrier answers on http://{arguments.host}:{server.server_port}")
        server.serve_forever()
    return 0


def sim_judge(platform: Platform, _: Arguments) -> int:
    from axdemand.simulator.judge import judge

    with platform.warehouse.lock(READER_WAITS_S):
        for line in judge(platform.warehouse, platform.world, platform.dataset):
            print(line)
    return 0


# A night ---------------------------------------------------------------------------------------


def night(platform: Platform, arguments: Arguments) -> int:
    from axdemand.orchestration import job_for, run_job

    job = arguments.job or job_for(platform.night)
    print(f"{job}, night of {platform.night}", flush=True)
    run = run_job(platform, job, show=arguments.verbose)
    if not run.succeeded:
        print("FAILED")
        return _failed(platform, run)
    print("done")
    if platform.warehouse.cost():
        print(f"BigQuery: {platform.warehouse.cost()}")
    _print_open_incidents(platform)
    return 0


def _failed(platform: Platform, run: "Run") -> int:
    """Say what went wrong and what to do about it. Returns the exit code."""
    for failure in run.failures:
        print(failure)
    for incident in platform.incidents.open():
        print(_one_line(incident))
        if incident.is_critical:
            print(f"  {incident.message}\n  {_remedy(incident)}")
    print(f"all that dbt said: {run.output}")
    return 1


def web(platform: Platform, arguments: Arguments) -> int:
    from axdemand.orchestration import serve

    serve(platform, arguments.host, arguments.port)


def status(platform: Platform, arguments: Arguments) -> int:
    """Each part is asked by itself: one that is broken must not hide how the others are."""
    print(f"{'night':20} {platform.night}")
    print(f"{'lake':20} {platform.lake.address}")
    parts: dict[str, Callable[[], str]] = {
        "AX landed": lambda: _last(platform.lake.nights("ax")),
        "carrier landed": lambda: _last(platform.lake.nights("carrier")),
        "warehouse built": lambda: _built(platform),
        "dataset published": lambda: _last(platform.dataset.dates()),
        "forecast published": lambda: _last(platform.forecasts.dates()),
        "next forecast by": lambda: _forecaster(platform),
    }
    code, said = 0, dict[str, str]()
    for name, ask in parts.items():
        try:
            said[name] = ask()
        except AxDemandError as error:
            said[name] = f"unknown: {error}"
            code = 1
        print(f"{name:20} {said[name]}")
    if platform.warehouse.cost():
        print(f"{'BigQuery':20} {platform.warehouse.cost()}")
    _print_open_incidents(platform)
    if arguments.check:
        late = [name for name, day in _due(platform).items() if said[name] != day.isoformat()]
        if late:
            print(f"late: {', '.join(late)}")
        if late or any(incident.is_critical for incident in platform.incidents.open()):
            code = 1
    return code


def _due(platform: Platform) -> dict[str, date]:
    """How far each part is when the job of the present night has done its work."""
    night = platform.night
    due = {"AX landed": night, "warehouse built": night}
    monday = night - night.weekday() * ONE_DAY
    landed = platform.lake.nights("ax")
    if landed and landed[0] <= monday:
        due |= {"dataset published": monday, "forecast published": monday}
    return due


def _built(platform: Platform) -> str:
    if not platform.warehouse.is_there():
        return "never"
    night = platform.incidents.built_on
    return night.isoformat() if night else "not to its end: run `axd night` again"


def _last(dates: list[date]) -> str:
    return dates[-1].isoformat() if dates else "never"


def verify(platform: Platform, _: Arguments) -> int:
    for source in SOURCES:
        print(f"{source}: {check_lake(platform.lake, source)} landed nights are as they were")
    for dataset in (platform.dataset, platform.forecasts):
        print(f"{dataset.name}: {check_published(dataset)} published files are as they were")
    return 0


def compare(platform: Platform, _: Arguments) -> int:
    """Exit code 1 if any row of any table is in only one of them."""
    print("DuckDB makes the same tables first, then BigQuery's are fetched", flush=True)
    tables, rows, different = 0, 0, 0
    with platform.compare() as compared:
        # From here on this only reads. Threads that wait for Google would hold up an orderly end
        # for minutes, so Ctrl+C simply ends it.
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        for found in compared:
            tables, rows = tables + 1, rows + found.rows
            if found.is_same:
                print(f"{found.table}: the same {found.rows:,} rows", flush=True)
                continue
            different += 1
            print(
                f"{found.table}: {len(found.only_here):,} rows are only in DuckDB and"
                f" {len(found.only_there):,} only in BigQuery"
            )
            for where, some in (("DuckDB", found.only_here), ("BigQuery", found.only_there)):
                for row in some[:ROWS_SHOWN]:
                    print(f"  only in {where}: {', '.join(map(str, row))}", flush=True)
    print(f"{tables - different} of {tables} tables have the same rows, {rows:,} in DuckDB's")
    return 1 if different else 0


def explain(platform: Platform, arguments: Arguments) -> int:
    from axdemand.explain import explain_day

    asked = (arguments.location, arguments.item, arguments.day)
    with platform.warehouse.lock(READER_WAITS_S):
        for line in explain_day(platform.warehouse, *asked):
            print(line)
    return 0


# Incidents, the catalogue and the model --------------------------------------------------------


def _print_open_incidents(platform: Platform) -> None:
    for incident in platform.incidents.open():
        print(_one_line(incident))


def _one_line(incident: Incident) -> str:
    kind = "CRITICAL" if incident.is_critical else "warning"
    since = f"since {incident.first_night}"
    end = "" if incident.is_open else f", resolved {incident.resolved_night}"
    return f"#{incident.id} {kind} {incident.check} ({incident.owner}), {since}{end}"


def _remedy(incident: Incident) -> str:
    return f"what to do: docs/runbook.md#{incident.runbook}"


def incidents_list(platform: Platform, arguments: Arguments) -> int:
    found = platform.incidents.all() if arguments.all else platform.incidents.open()
    for incident in found:
        print(_one_line(incident))
    if not found:
        print("no incidents" if arguments.all else "no open incidents")
    return 0


def incidents_show(platform: Platform, arguments: Arguments) -> int:
    incident, events = platform.incidents.get(arguments.number)
    print(_one_line(incident))
    print(_remedy(incident))
    if incident.returned_after is not None:
        print(f"the same check failed in #{incident.returned_after} not long before")
    print(incident.message)
    for row in incident.sample:
        print("  " + ", ".join(f"{name}={value}" for name, value in row.items()))
    for event in events:
        print(f"{event.night} {event.kind} by {event.who}: {event.note}")
    return 0


def incidents_acknowledge(platform: Platform, arguments: Arguments) -> int:
    who = _who(arguments)
    platform.incidents.acknowledge(arguments.number, platform.night, who, arguments.note)
    return 0


def incidents_resolve(platform: Platform, arguments: Arguments) -> int:
    who = _who(arguments)
    platform.incidents.resolve(arguments.number, platform.night, who, arguments.note)
    return 0


def _who(arguments: Arguments) -> str:
    """Who does this. A container can run as a user that nobody has given a name."""
    try:
        return arguments.who or getpass.getuser()
    except (KeyError, OSError) as error:
        raise AxDemandError("this user has no name here: say who it is with --who") from error


def catalogue_check(platform: Platform, _: Arguments) -> int:
    check_catalogue(platform.warehouse.manifest, platform.catalogue)
    print("every model keeps the rules, and the page and the contract are up to date")
    return 0


def catalogue_write(platform: Platform, arguments: Arguments) -> int:
    version = write_catalogue(
        platform.warehouse.manifest, platform.catalogue, new_version=arguments.new_version
    )
    print(f"wrote {platform.catalogue.page.name}; the dataset's contract is at version {version}")
    return 0


def model_choose(platform: Platform, arguments: Arguments) -> int:
    platform.registry.choose(arguments.version, _who(arguments))
    print(f"forecasts are made by {_forecaster(platform)}, until `axd model auto`")
    return 0


def model_auto(platform: Platform, _: Arguments) -> int:
    platform.registry.ask_backtest_again()
    print("the next training decides again what makes the forecasts")
    return 0


def _forecaster(platform: Platform) -> str:
    who = platform.registry.chosen_by()
    name = platform.registry.champion_name() or "the planner's rule alone"
    return name + (f", chosen by {who}" if who else "")


# Arguments -------------------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="axd", description=__doc__)
    parser.add_argument("--version", action="version", version=version("ax-demand-platform"))
    parser.add_argument("-v", "--verbose", action="store_true", help="log every step")
    commands = parser.add_subparsers(required=True, metavar="command")
    _add_sim(commands.add_parser("sim", help="the invented chain"))
    one = _add(commands, "night", night, "run the job of the present night")
    one.add_argument(
        "--job", choices=["nightly", "monday", "landing", "publish"], help="another job"
    )
    one = _add(commands, "web", web, "Dagster's pages and its schedules, until Ctrl+C")
    one.add_argument("--host", default="127.0.0.1")
    one.add_argument("--port", type=int, default=3000)
    one = _add(commands, "status", status, "how far everything is, and what is wrong")
    one.add_argument(
        "--check", action="store_true", help="fail when a part is late or an incident is critical"
    )
    _add(commands, "verify", verify, "read every landed and published file again")
    _add(commands, "compare", compare, "build in DuckDB too, and compare every row with BigQuery's")
    one = _add(commands, "explain", explain, "what makes up one day of one item in one store")
    one.add_argument("location")
    one.add_argument("item")
    one.add_argument("day", type=date.fromisoformat)
    _add_incidents(commands.add_parser("incidents", help="troubles with the data"))
    group = commands.add_parser("catalogue", help="the rules of the models, the page, the contract")
    parts = group.add_subparsers(required=True, metavar="action")
    _add(parts, "check", catalogue_check, "fail when a rule is broken or a file is out of date")
    one = _add(parts, "write", catalogue_write, "bring the page and the contract up to date")
    one.add_argument("--new-version", action="store_true", help="allow a breaking change")
    group = commands.add_parser("model", help="which model makes the forecast")
    parts = group.add_subparsers(required=True, metavar="action")
    one = _add(parts, "use", model_choose, "go back to a version, and stay with it")
    one.add_argument("version", type=int)
    one.add_argument("--who", help="the name to write down, if not this user's")
    one = _add(parts, "rule", model_choose, "use the planner's rule alone, and stay with it")
    one.add_argument("--who", help="the name to write down, if not this user's")
    one.set_defaults(version=None)
    _add(parts, "auto", model_auto, "let the backtest decide again")
    return parser


def _add(parsers: "argparse._SubParsersAction[argparse.ArgumentParser]", name: str,
         command: Command, about: str) -> argparse.ArgumentParser:  # fmt: skip
    parser = parsers.add_parser(name, help=about, description=about)
    parser.set_defaults(command=command)
    return parser


def _add_sim(parser: argparse.ArgumentParser) -> None:
    from axdemand.simulator.faults import FAULTS
    from axdemand.simulator.world import SIZES

    parts = parser.add_subparsers(required=True, metavar="action")
    one = _add(parts, "build", sim_build, "invent a chain and play its days")
    one.add_argument("--size", choices=SIZES, default="demo")
    one.add_argument("--seed", type=int, default=7)
    one.add_argument("--anew", action="store_true", help="delete what was landed and published")
    one.add_argument("--keep", action="store_true", help="only what is missing of a chain")
    one = _add(parts, "advance", sim_advance, "let a day pass in the chain")
    faults = "; ".join(f"{name}: {fault.about}" for name, fault in FAULTS.items())
    one.add_argument("--fault", choices=FAULTS, help=f"a trouble. {faults}")
    one = _add(parts, "play", sim_play, "let several nights pass and work through each")
    one.add_argument("--nights", type=_positive, default=8)
    one.add_argument("--build-nightly", action="store_true", help="and not only on Mondays")
    _add(parts, "load-sqlserver", sim_load_sqlserver, "make the chain's SQL Server database anew")
    one = _add(parts, "carrier", sim_carrier, "serve the invented carrier's API")
    one.add_argument("--host", default="127.0.0.1")
    one.add_argument("--port", type=int, default=8765)
    _add(parts, "judge", sim_judge, "compare the warehouse with what truly happened")


def _add_incidents(parser: argparse.ArgumentParser) -> None:
    parts = parser.add_subparsers(required=True, metavar="action")
    one = _add(parts, "list", incidents_list, "the open ones")
    one.add_argument("--all", action="store_true", help="and the resolved ones")
    _add(parts, "show", incidents_show, "one with its history").add_argument("number", type=int)
    for name, command, about in (
        ("acknowledge", incidents_acknowledge, "say that somebody looks into it"),
        ("resolve", incidents_resolve, "close it by hand, with the reason"),
    ):
        one = _add(parts, name, command, about)
        one.add_argument("number", type=int)
        one.add_argument("--note", required=True)
        one.add_argument("--who", help="the name to write down, if not this user's")


def _positive(text: str) -> int:
    number = int(text)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def main() -> int:
    arguments = _parser().parse_args()
    # The level is the handler's: Dagster sets its own loggers to say everything.
    handler = logging.StreamHandler()
    handler.setLevel(logging.INFO if arguments.verbose else logging.WARNING)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    command: Command = arguments.command
    try:
        settings = load_settings()
        code = command(Platform(settings), arguments)
        sys.stdout.flush()
        return code
    except BrokenPipeError:
        # Whoever read this has seen enough: `head`, for example. What is left goes nowhere, or
        # Python would try once more to print it.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return CLOSED_PIPE
    except AxDemandError as error:
        print(f"axd: {error}", file=sys.stderr)
        return 1
    except OSError as error:
        if error.errno not in (errno.ENOSPC, errno.EDQUOT):
            raise
        print(
            f"axd: the disk of {settings.data_dir} is full. Make room and run this again:"
            " what is landed and published is whole",
            file=sys.stderr,
        )
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
