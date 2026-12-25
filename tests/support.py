"""What several tests need."""

from pathlib import Path
from typing import Any

from axdemand.config import PROJECT_ROOT
from axdemand.simulator.world import World

SEED = 7


def digests(world: World) -> dict[str, Any]:
    """The rows of each table of the journal and of the truth: how many, and one number for all."""
    with world.open_journal() as connection:
        connection.register("truth", connection.read_parquet(str(world.truth)))
        names = connection.execute("select table_name from duckdb_tables()").fetchall()
        return {
            name: connection.execute(
                f"select count(*), bit_xor(hash(t)) from {name} as t"
            ).fetchall()[0]
            for (name,) in [*sorted(names), ("truth",)]
        }


def project_file(*parts: str) -> Path:
    return PROJECT_ROOT.joinpath(*parts)
