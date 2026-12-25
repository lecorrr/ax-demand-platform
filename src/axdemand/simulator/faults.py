"""Troubles for the invented chain. Each begins with a night and ends with it."""

from axdemand.errors import SimulationError
from axdemand.simulator.sqlserver import AxStandIn
from axdemand.simulator.world import World

FAULTS = ("carrier-down", "lost-changes")


def begin_next_night(
    world: World, fault: str | None = None, stand_in: AxStandIn | None = None
) -> None:
    """Let a day pass in the chain, with a fault if one is named.

    A night begins in SQL Server first and then in the chain's own state. When a process is killed
    between the two, the next call finishes the night.
    """
    if fault is not None and fault not in FAULTS:
        raise SimulationError(f"no fault {fault!r}: choose from {', '.join(FAULTS)}")
    night = world.next_night()
    state = world.state().model_copy(
        update={
            "night": night,
            "carrier_is_down": fault == "carrier-down",
            "changes_are_lost": fault == "lost-changes",
        }
    )
    if stand_in is not None:
        with world.open_journal() as journal:
            stand_in.advance(journal, night, changes_are_lost=state.changes_are_lost)
    world.save_state(state)
