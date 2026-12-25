"""What happens in the invented chain between two landings."""

from axdemand.simulator.world import World


def begin_next_night(world: World) -> None:
    """Let a day pass in the chain."""
    night = world.next_night()
    world.save_state(world.state().model_copy(update={"night": night}))
