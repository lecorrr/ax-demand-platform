"""The command line, `axd`. It reads arguments and prints; the work is done elsewhere."""

import argparse
import logging
import os
import sys
from collections.abc import Callable
from datetime import date
from importlib.metadata import version
from typing import TYPE_CHECKING

from axdemand.config import load_settings
from axdemand.errors import AxDemandError
from axdemand.nights import ONE_DAY
from axdemand.platform import Platform
from axdemand.quality import Incident

if TYPE_CHECKING:
    from axdemand.orchestration import Run  # Dagster takes seconds to import

Arguments = argparse.Namespace
Command = Callable[[Platform, Arguments], int]

# What a shell reports of a program that nobody listens to any more.
CLOSED_PIPE = 141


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
    _print_open_incidents(platform)
    return 0


def _failed(platform: Platform, run: "Run") -> int:
    """Say what went wrong. Returns the exit code."""
    for failure in run.failures:
        print(failure)
    for incident in platform.incidents.open():
        print(_one_line(incident))
        if incident.is_critical:
            print(f"  {incident.message}")
    print(f"all that dbt said: {run.output}")
    return 1


def status(platform: Platform, _: Arguments) -> int:
    night = platform.night
    rows = {
        "night": night,
        "AX landed": _last(platform.lake.nights("ax")),
        "carrier landed": _last(platform.lake.nights("carrier")),
        "warehouse built": _built(platform),
        "dataset published": _last(platform.dataset.dates()),
        "forecast published": _last(platform.forecasts.dates()),
        "next forecast by": _forecaster(platform),
    }
    for name, value in rows.items():
        print(f"{name:20} {value}")
    _print_open_incidents(platform)
    return 0


def _built(platform: Platform) -> str:
    if not platform.warehouse.database.is_file():
        return "never"
    night = platform.warehouse.built_on
    return night.isoformat() if night else "not to its end: run `axd night` again"


def _last(dates: list[date]) -> str:
    return dates[-1].isoformat() if dates else "never"


# Incidents and the model -----------------------------------------------------------------------


def _print_open_incidents(platform: Platform) -> None:
    for incident in platform.incidents.open():
        print(_one_line(incident))


def _one_line(incident: Incident) -> str:
    kind = "CRITICAL" if incident.is_critical else "warning"
    since = f"since {incident.first_night}"
    end = "" if incident.is_open else f", resolved {incident.resolved_night}"
    return f"#{incident.id} {kind} {incident.check} ({incident.owner}), {since}{end}"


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
    _add(commands, "status", status, "how far everything is, and what is wrong")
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
        code = command(Platform(load_settings()), arguments)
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
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
