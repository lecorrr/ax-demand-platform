"""Troubles for the invented chain. Each begins with a night and ends with it."""

from axdemand.errors import SimulationError
from axdemand.simulator.world import World

FAULTS = ("carrier-down", "lost-changes")


def begin_next_night(world: World, fault: str | None = None) -> None:
    """Let a day pass in the chain, with a fault if one is named."""
    if fault is not None and fault not in FAULTS:
        raise SimulationError(f"no fault {fault!r}: choose from {', '.join(FAULTS)}")
    night = world.next_night()
    world.save_state(
        world.state().model_copy(
            update={
                "night": night,
                "carrier_is_down": fault == "carrier-down",
                "changes_are_lost": fault == "lost-changes",
            }
        )
    )
