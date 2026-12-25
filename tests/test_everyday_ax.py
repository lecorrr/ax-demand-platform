"""What every AX in use has, beside the same chain without it."""

import shutil
from pathlib import Path

import duckdb
from everyday import add_everyday_rows
from support import Chain

from axdemand.simulator.world import World


def test_everyday_rows_change_no_number(built: Chain, tiny_world: World, tmp_path: Path) -> None:
    folder = tmp_path / "data"
    shutil.copytree(tiny_world.folder, folder / "sim")
    chain = Chain.at(folder)
    add_everyday_rows(chain.platform.world)
    chain.land_until(built.platform.night)
    assert {finding.check for finding in chain.build()} == set(built.open_incidents())
    assert _changed_tables(chain, built) == {}


def _changed_tables(chain: Chain, other: Chain) -> dict[str, int]:
    """The tables others read that are not the same in both, with the number of rows that differ."""
    with duckdb.connect() as connection:
        for name, one in (("one", chain), ("other", other)):
            connection.execute(f"attach '{one.platform.warehouse.database}' as {name} (read_only)")
        names = connection.execute(
            """
            select table_name from duckdb_tables()
            where
                database_name = 'one'
                and regexp_matches(table_name, '^(fct|dim|demand|promotion)_')
            """
        ).fetchall()
        assert len(names) > 10
        changed = {}
        for (name,) in names:
            a, b = f"from one.{name}", f"from other.{name}"
            ((rows,),) = connection.execute(
                f"""
                select
                    (select count(*) from ((select * {a}) except all (select * {b})))
                    + (select count(*) from ((select * {b}) except all (select * {a})))
                """
            ).fetchall()
            if rows:
                changed[name] = rows
        return changed
