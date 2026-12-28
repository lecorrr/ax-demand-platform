"""The dbt project on BigQuery: the same tables and the same findings as on DuckDB.

BigQuery itself is not at hand here, so the models run on its emulator, which reads SQL with
Google's own parser. What that does and does not show is in docs/bigquery.md.
"""

import json
import os
import subprocess
import sys
from collections import Counter
from collections.abc import Iterable, Iterator
from datetime import date
from decimal import Decimal
from graphlib import TopologicalSorter
from pathlib import Path
from typing import Any

import duckdb
import pytest
from emulator import PROJECT, Emulator
from everyday import add_everyday_rows
from support import HISTORY_DAYS, SEED, Chain, project_file, service

from axdemand.contracts import ax_tables
from axdemand.errors import WarehouseError
from axdemand.simulator import world
from axdemand.simulator.chain import Size

# The emulator joins row by row, so the chain is as small as one can be.
SMALLEST = Size(3, 9, date(2026, 1, 5), date(2026, 3, 2), date(2026, 3, 9))
WEEK = (
    "late-correction", "unknown-code", "lost-changes", "inventory-close", "balance-drift",
    "double-posting", "archived-papers",
)  # fmt: skip
# A profile with a token asks nobody for credentials, and compiling does not use it.
PROFILE = f"""
axdemand:
  target: bigquery
  outputs:
    bigquery:
      type: bigquery
      method: oauth-secrets
      token: never-sent
      project: {PROJECT}
      dataset: axdemand
      threads: 4
"""

Node = dict[str, Any]


def _compiled(folder: Path) -> dict[str, Node]:
    """Every node of the project with its SQL for BigQuery. Nothing is asked of BigQuery."""
    folder.mkdir()
    (folder / "profiles.yml").write_text(PROFILE)
    command = [
        *(sys.executable, "-m", "dbt.cli.main", "compile", "--quiet"),
        *("--no-populate-cache", "--no-introspect", "--profiles-dir", str(folder)),
        *("--target-path", str(folder / "target"), "--log-path", str(folder / "logs")),
        *("--vars", json.dumps({"days_before_first_snapshot": HISTORY_DAYS})),
    ]
    done = subprocess.run(  # noqa: S603
        command,
        cwd=project_file("warehouse"),
        env={**os.environ, "AXD_DATA_DIR": str(folder)},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    manifest = json.loads((folder / "target" / "manifest.json").read_text("utf-8"))
    nodes: dict[str, Node] = manifest["nodes"]
    return nodes


def test_every_model_and_every_check_has_sql_for_bigquery(tmp_path: Path, built: Chain) -> None:
    nodes = _compiled(tmp_path / "bigquery")
    assert nodes.keys() == built.platform.warehouse.manifest["nodes"].keys()
    for node in nodes.values():
        if node["resource_type"] != "seed":
            sql = node["compiled_code"]
            assert "read_parquet" not in sql, node["name"]
            assert "timezone(" not in sql, node["name"]


def _eventful_week(folder: Path) -> Chain:
    """The smallest chain after its first week, with every trouble in it, built on DuckDB."""
    world.build_world(folder / "sim", "smallest", SEED)
    chain = Chain.at(folder)
    add_everyday_rows(chain.platform.world)
    chain.land()
    for fault in WEEK:
        chain.next_night(fault)
    chain.platform.warehouse.dbt("seed", "--quiet")
    chain.platform.warehouse.dbt("run", "--quiet")
    with pytest.raises(WarehouseError, match="ledger_codes_are_known"):
        chain.platform.warehouse.dbt("test", "--quiet")
    return chain


def _in_order(nodes: dict[str, Node], kind: str) -> Iterator[Node]:
    """The nodes of a kind, each after everything it reads."""
    parents = {name: node["depends_on"].get("nodes", ()) for name, node in nodes.items()}
    for name in TopologicalSorter(parents).static_order():
        if name in nodes and nodes[name]["resource_type"] == kind:
            yield nodes[name]


def _load(emulator: Emulator, chain: Chain, warehouse: duckdb.DuckDBPyConnection) -> None:
    """What was landed, and the seeds: all that the models read."""
    lake = chain.platform.settings.data_dir / "lake"
    landed = [("ax_raw", "ax", name) for name in ["landed_tables", *ax_tables()]]
    for dataset, source, table in [*landed, ("carrier_raw", "carrier", "shipments")]:
        files = str(lake / source / "night=*" / f"{table}.parquet")
        rows = warehouse.read_parquet(files, union_by_name=True, hive_partitioning=False)
        emulator.load(dataset, table, rows)
    for seed in project_file("warehouse", "seeds").glob("*.csv"):
        emulator.load("axdemand", seed.stem, warehouse.table(seed.stem))


def _agree(expected: duckdb.DuckDBPyRelation, found: Iterable[tuple[Any, ...]]) -> bool:
    """Whether both engines have the same rows, in whatever order."""
    kinds = [str(kind) for kind in expected.types]

    def counted(rows: Iterable[tuple[Any, ...]]) -> Counter[tuple[object, ...]]:
        return Counter(
            tuple(_value(value, kind) for value, kind in zip(row, kinds, strict=True))
            for row in rows
        )

    return counted(expected.fetchall()) == counted(found)


def _value(value: Any, kind: str) -> object:
    if value is None:
        return None
    if kind.startswith("DECIMAL") or kind in {"BIGINT", "INTEGER", "HUGEINT"}:
        return Decimal(value).normalize()
    if kind == "DOUBLE":
        return round(float(value), 9)
    return str(value).lower() if kind == "BOOLEAN" else str(value)


@pytest.mark.bigquery
def test_bigquery_makes_the_same_tables_and_finds_the_same_trouble(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    emulator = Emulator(service("AXD_TEST_BIGQUERY", "the BigQuery emulator"))
    monkeypatch.setitem(world.SIZES, "smallest", SMALLEST)
    chain = _eventful_week(tmp_path / "data")
    nodes = _compiled(tmp_path / "bigquery")
    for dataset in ("ax_raw", "carrier_raw", "axdemand"):
        emulator.make_dataset(dataset)
    found = {}
    different = []
    with chain.platform.warehouse.read() as warehouse:
        _load(emulator, chain, warehouse)
        for model in _in_order(nodes, "model"):
            name, table = model["name"], model["relation_name"]
            emulator.run(f"create or replace table {table} as {model['compiled_code']}")
            expected = warehouse.table(name)
            found[name] = emulator.run(f"select {', '.join(expected.columns)} from {table}")
            if not _agree(expected, found[name]):
                different.append(name)
        assert all(found.values()), "a table without rows would show nothing"
        troubles = set()
        for check in _in_order(nodes, "test"):
            rows = emulator.run(check["compiled_code"])
            if rows:
                troubles.add(check["name"])
            if not _agree(warehouse.table(f'main_checks."{check["alias"]}"'), rows):
                different.append(check["name"])
    assert different == []
    assert troubles == {
        "ledger_codes_are_known", "posted_rows_are_still_in_ax", "restored_stock_matches_ax",
        "till_sales_match_the_ledger",
    }  # fmt: skip
