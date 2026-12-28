"""The warehouse: the dbt project, the DuckDB file it fills, and what a dbt run says of itself.

With AXD_WAREHOUSE=bigquery its tables are in BigQuery: `cloud_warehouse.py`.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cached_property
from importlib.metadata import version
from pathlib import Path
from typing import Any, ClassVar

import duckdb

from axdemand.errors import WarehouseError
from axdemand.folders import flush, folder_lock, sha256_of

DBT_TIMEOUT_S = 3600
SAMPLE_ROWS = 5
# What a build writes besides its tables, and what is written about it.
ROOM_FOR_LOGS = 100 * 2**20

# A build is two runs of dbt: first the tables, each after the unit tests of its model, then the
# checks of what is in them. dbt would do it in one, but then a failed check keeps back what depends
# on it, and the warehouse is left with tables of two different nights.
MAKE_TABLES = ("build", "--exclude-resource-type", "test")
CHECK_TABLES = ("test", "--exclude-resource-type", "unit_test")
ONLY_TABLES = (*MAKE_TABLES, "--exclude-resource-type", "unit_test")


@dataclass(frozen=True)
class Warehouse:
    """Where the dbt project is, and the folder with the lake and the DuckDB file."""

    dbt_dir: Path
    data_dir: Path
    days_before_first_snapshot: int = 364
    # What DuckDB may take of the machine. What needs more goes on in files beside the database.
    memory_limit: str = "4GB"

    # The dbt command that describes the project.
    describe: ClassVar[tuple[str, ...]] = ("parse",)

    @property
    def name(self) -> str:
        """Which tables these are, for the incident book and for a person."""
        return self.database.name

    @property
    def database(self) -> Path:
        return self.data_dir / "warehouse.duckdb"

    @property
    def target(self) -> Path:
        return self.data_dir / "dbt"

    @property
    def environment(self) -> dict[str, str]:
        """What dbt has to be told besides its arguments."""
        return {
            "AXD_DATA_DIR": str(self.data_dir.resolve()),
            "AXD_MEMORY_LIMIT": self.memory_limit,
            "AXD_WAREHOUSE": "duckdb",
            "DBT_PROFILES_DIR": str(self.dbt_dir),
            "DBT_TARGET_PATH": str(self.target.resolve()),
            "DBT_LOG_PATH": str((self.target / "logs").resolve()),
        }

    @property
    def variables(self) -> list[str]:
        """The arguments that carry this installation's variables to dbt."""
        values = {"days_before_first_snapshot": self.days_before_first_snapshot}
        return ["--vars", json.dumps(values)]

    def dbt(self, *arguments: str) -> None:
        """Run dbt and wait. Its output is shown only when it fails."""
        self.target.mkdir(parents=True, exist_ok=True)
        command = [sys.executable, "-m", "dbt.cli.main", *arguments, *self.variables]
        try:
            done = subprocess.run(  # noqa: S603  # our own arguments, no shell
                command,
                cwd=self.dbt_dir,
                env={**os.environ, **self.environment},
                capture_output=True,
                text=True,
                timeout=DBT_TIMEOUT_S,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise WarehouseError(f"dbt {arguments[0]} took over {DBT_TIMEOUT_S} s") from error
        if done.returncode != 0:
            last_lines = "\n".join(done.stdout.strip().splitlines()[-30:])
            raise WarehouseError(f"dbt {arguments[0]} failed:\n{last_lines}\n{done.stderr}")

    @contextmanager
    def lock(self, wait_s: float = DBT_TIMEOUT_S) -> Iterator[None]:
        """Let nobody build meanwhile, as long as this takes. A second build waits."""
        with folder_lock(self.target, wait_s=wait_s):
            yield

    def prepare(self) -> None:
        """Make sure that a build can begin. It writes its tables beside the old ones, so it takes
        the same room again.

        On a disk that filled up meanwhile there would be none for the incident either.
        """
        old = self.database.stat().st_size if self.database.is_file() else 0
        free = shutil.disk_usage(self.data_dir).free
        if free < old + ROOM_FOR_LOGS:
            raise WarehouseError(
                f"{free >> 20} MB are free in {self.data_dir}, and a build takes"
                f" {(old + ROOM_FOR_LOGS) >> 20}"
            )

    def note(self, run_results: dict[str, Any]) -> None:
        """Keep what a run of dbt was billed. Nobody is paid for what DuckDB does."""

    def cost(self) -> str:
        """What the last build was billed, for a person. Empty if there is nothing to say."""
        return ""

    # Reading ----------------------------------------------------------------------------------

    @cached_property
    def manifest(self) -> dict[str, Any]:
        """dbt's description of the project, kept because it takes seconds to make."""
        path = self.target / f"manifest-{self._project_digest()}.json"
        try:
            found: dict[str, Any] = json.loads(path.read_bytes())
        except (FileNotFoundError, ValueError):
            found = self._describe_project(path)
        return found

    def _project_digest(self) -> str:
        """What the description depends on, as one hash.

        The times of the files would not do: an older version of the code has older files.
        """
        parts = [version("dbt-core"), json.dumps(self.environment), *self.variables]
        for name in ("dbt_project.yml", "profiles.yml", "models", "macros", "tests", "seeds"):
            path = self.dbt_dir / name
            for file in sorted(path.rglob("*")) if path.is_dir() else [path]:
                if file.is_file():
                    parts += [str(file.relative_to(self.dbt_dir)), sha256_of(file)]
        return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]

    def _describe_project(self, path: Path) -> dict[str, Any]:
        """Let dbt describe the project, and keep that as `path` in place of older descriptions."""
        self.target.mkdir(parents=True, exist_ok=True)
        # Beside it first, so that nobody who starts at the same time reads half of it.
        with tempfile.TemporaryDirectory(dir=self.target) as folder:
            self.dbt(*self.describe, "--target-path", folder)
            made = Path(folder, "manifest.json")
            found: dict[str, Any] = json.loads(made.read_bytes())
            flush(made)
            made.replace(path)
        for other in self.target.glob("manifest*.json"):
            if other != path:
                other.unlink(missing_ok=True)
        return found

    def is_there(self) -> bool:
        """Whether a build has ever begun."""
        return self.database.is_file()

    @contextmanager
    def read(
        self, *tables: str, only: Mapping[str, str] | None = None
    ) -> Iterator[duckdb.DuckDBPyConnection]:
        """A connection that has at least these tables and cannot change them.

        Of a table with the columns in `only` it may have no other rows than those with these
        values. Here every table is at hand, so nothing has to be left out.
        """
        if not self.is_there():
            raise WarehouseError(f"no warehouse at {self.database}: run `axd night` first")
        config: dict[str, str | bool | int | float | list[str]] = {
            "memory_limit": self.memory_limit
        }
        with (
            errors_as_ours(),
            duckdb.connect(str(self.database), read_only=True, config=config) as connection,
        ):
            yield connection

    def first_rows(self, relation: str, count: int) -> list[dict[str, Any]]:
        """Some rows of a table that dbt has made, by the name dbt has for it."""
        with self.read() as connection:
            # The name comes from dbt's own description.
            rows = connection.execute(f"select * from {relation} limit {count}")  # noqa: S608
            names = [column[0] for column in rows.description or []]
            return [dict(zip(names, row, strict=True)) for row in rows.fetchall()]


@contextmanager
def errors_as_ours() -> Iterator[None]:
    try:
        yield
    except duckdb.Error as error:
        raise WarehouseError(f"the warehouse cannot be read: {error}") from error


@dataclass(frozen=True)
class Finding:
    """What one check, or one model that could not be built, says after a dbt run."""

    check: str
    is_critical: bool
    passed: bool
    owner: str
    runbook: str
    failures: int
    message: str
    sample: list[dict[str, str]]


def findings(warehouse: Warehouse, run_results: dict[str, Any]) -> list[Finding]:
    """What every check and every model that ran has to say. Skipped ones have nothing.

    dbt finishes them in any order. Here they come in that of their names, so that the same trouble
    gives the same incidents the same numbers.
    """
    nodes = {**warehouse.manifest["nodes"], **warehouse.manifest["unit_tests"]}
    found = []
    for result in run_results["results"]:
        node = nodes.get(result["unique_id"])
        if node is None or result["status"] == "skipped":
            continue
        if node["resource_type"] == "test":
            found.append(_check_finding(warehouse, node, result))
        else:
            found.append(_code_finding(warehouse, node, result))
    return sorted(found, key=lambda finding: finding.check)


def _code_finding(warehouse: Warehouse, node: dict[str, Any], result: dict[str, Any]) -> Finding:
    """A model that was built, or a unit test that passed, or not.

    What went well is a finding too: it ends the incident of the night on which it did not. After a
    unit test that fails dbt skips the model, so the tables of the night before are still there.
    """
    passed = result["status"] not in {"error", "fail"}
    is_test = node["resource_type"] == "unit_test"
    return Finding(
        check=node["name"] if is_test else f"{node['name']} is built",
        is_critical=True,
        passed=passed,
        owner=_owner(warehouse, node),
        runbook="model-failed",
        failures=0 if passed else 1,
        message="" if passed else str(result["message"]).strip(),
        sample=[],
    )


def _check_finding(warehouse: Warehouse, node: dict[str, Any], result: dict[str, Any]) -> Finding:
    passed = result["status"] == "pass"
    failures = int(result["failures"] or 0)
    message = "1 row breaks this rule" if failures == 1 else f"{failures} rows break this rule"
    if result["status"] == "error":
        message = str(result["message"]).strip()
    return Finding(
        check=node["name"],
        # dbt has weighed how many rows there are. A check that could not be worked out is an error.
        is_critical=result["status"] in ("fail", "error"),
        passed=passed,
        owner=_owner(warehouse, node),
        runbook=node["config"].get("meta", {}).get("runbook", "model-rule-broken"),
        failures=failures,
        message="" if passed else message,
        sample=[] if passed or not failures else _sample(warehouse, node["relation_name"]),
    )


def _owner(warehouse: Warehouse, node: dict[str, Any]) -> str:
    """The group of the node, or of the first model a check reads."""
    if node["config"].get("group"):
        return str(node["config"]["group"])
    nodes = warehouse.manifest["nodes"]
    # A seed depends on nothing and says so by leaving the list out.
    parents = [nodes[name] for name in node["depends_on"].get("nodes", ()) if name in nodes]
    groups = [parent["config"].get("group") for parent in parents]
    return next((str(group) for group in groups if group), "demand_data")


def _sample(warehouse: Warehouse, relation: str | None) -> list[dict[str, str]]:
    """The first rows a failed check stored, as text."""
    rows = warehouse.first_rows(relation, SAMPLE_ROWS) if relation else []
    return [{name: str(value) for name, value in row.items()} for row in rows]
