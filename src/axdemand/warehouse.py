"""The warehouse: the dbt project and the DuckDB file it fills."""

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import duckdb

from axdemand.errors import WarehouseError

DBT_TIMEOUT_S = 3600


@dataclass(frozen=True)
class Warehouse:
    """Where the dbt project is, and the folder with the lake and the DuckDB file."""

    dbt_dir: Path
    data_dir: Path
    days_before_first_snapshot: int = 364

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
    def read(self) -> Iterator[duckdb.DuckDBPyConnection]:
        """A connection that cannot change anything."""
        if not self.database.is_file():
            raise WarehouseError(f"no warehouse at {self.database}: build it first")
        try:
            connection = duckdb.connect(str(self.database), read_only=True)
        except duckdb.Error as error:
            raise WarehouseError(f"the warehouse cannot be read now: {error}") from error
        try:
            yield connection
        except duckdb.Error as error:
            raise WarehouseError(f"reading the warehouse failed: {error}") from error
        finally:
            connection.close()
