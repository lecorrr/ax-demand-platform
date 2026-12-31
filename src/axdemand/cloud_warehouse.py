"""The warehouse in BigQuery: the same dbt project, made out of the lake in the bucket.

Before a build BigQuery loads every landed file again, all files of a table in one job. That costs
nothing, and nobody has to remember what a table holds: it is what the lake's log says. Then every
query of the build is priced by a dry run, which costs nothing either. If they read more than is
allowed, none of them is run.
"""

from collections.abc import Iterable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
from pydantic import BaseModel, ConfigDict

from axdemand.bigquery import BigQuery
from axdemand.errors import BigQueryError, WarehouseError
from axdemand.folders import flush
from axdemand.lake import SOURCES, Lake, Manifest
from axdemand.warehouse import Warehouse, errors_as_ours

# How many answers of BigQuery are waited for at a time.
JOBS = 8
GB = 10**9


class Cost(BaseModel):
    """What the last build took of BigQuery, in bytes."""

    model_config = ConfigDict(frozen=True)

    # What the dry runs said, and how many queries read a table that was not there yet. The very
    # first build makes nearly all of its tables itself.
    at_most: int
    without_price: int
    billed: int = 0
    # Why Google has not said what it billed.
    not_said: str = ""


@dataclass(frozen=True, kw_only=True)
class CloudWarehouse(Warehouse):
    """Tables in a dataset of BigQuery that this data folder has for itself."""

    lake: Lake
    bigquery: BigQuery
    project: str
    dataset: str
    location: str
    account: str
    # What a build may be billed for.
    max_gb: int

    # With the SQL of every query, because each has a price.
    describe = (
        *("compile", "--target", "bigquery_on_paper"),
        *("--no-introspect", "--no-populate-cache"),
    )

    @property
    def name(self) -> str:
        return f"{self.project}.{self.dataset} in BigQuery"

    @property
    def target(self) -> Path:
        return super().target / "bigquery"

    @property
    def environment(self) -> dict[str, str]:
        return {
            **super().environment,
            "AXD_WAREHOUSE": "bigquery",
            "AXD_BIGQUERY_PROJECT": self.project,
            "AXD_BIGQUERY_DATASET": self.dataset,
            "AXD_BIGQUERY_LOCATION": self.location,
            "AXD_BIGQUERY_ACCOUNT": self.account,
            "AXD_BIGQUERY_MAX_GB": str(self.max_gb),
            # Asked for in this project, and not in the one gcloud was last used with.
            "GOOGLE_CLOUD_QUOTA_PROJECT": self.project,
        }

    def prepare(self) -> None:
        self.bigquery.claim(self._mark, self._name_of_data_folder())
        self._load()
        self._price()

    def is_there(self) -> bool:
        return self.bigquery.has(self._mark)

    # The landed nights ------------------------------------------------------------------------

    @property
    def _mark(self) -> str:
        """The table that says which data folder the others are built from.

        What is known to be wrong with them is in the incident book of that folder. So a second
        folder must not build there, and must not publish what is there.
        """
        return f"{self.project}.{self.dataset}.built_from"

    def _name_of_data_folder(self) -> str:
        path = self.data_dir / "name-in-bigquery"
        if not path.is_file():
            unfinished = path.with_suffix(".unfinished")
            unfinished.write_text(uuid4().hex, "utf-8")
            flush(unfinished)
            unfinished.replace(path)
        return path.read_text("utf-8")

    def _load(self) -> None:
        landed = {
            source: [self.lake.manifest(source, night) for night in self.lake.nights(source)]
            for source in SOURCES
        }
        tables = self.manifest["sources"].values()
        with ThreadPoolExecutor(JOBS) as pool:
            list(pool.map(lambda table: self._load_table(table, landed), tables))

    def _load_table(self, table: dict[str, Any], landed: dict[str, list[Manifest]]) -> None:
        name = table["name"]
        nights = [night for night in landed[table["source_name"]] if name in night.tables]
        if not nights:
            raise WarehouseError(f"{name} has not been landed yet")
        files = [self.lake.file(night, name) for night in nights]
        # A column that came later is empty in the files from before.
        schema = pa.unify_schemas([pq.read_schema(file) for file in files])
        addresses = [self.lake.address_of(night, name) for night in nights]
        rows = self.bigquery.load(_plain(table["relation_name"]), schema, addresses, "_night")
        expected = sum(night.tables[name].rows for night in nights)
        if rows != expected:
            raise WarehouseError(f"BigQuery took {rows} rows of {name}, and {expected} were landed")

    # What it costs ----------------------------------------------------------------------------

    def _price(self) -> None:
        """Ask what each query would be billed for, and refuse a build that is too dear.

        What has no price yet is held by the limit of a single query, which is the same.
        """
        nodes = self.manifest["nodes"].values()
        queries = [
            node["compiled_code"] for node in nodes if node["resource_type"] in {"model", "test"}
        ]
        with ThreadPoolExecutor(JOBS) as pool:
            prices = list(pool.map(self.bigquery.price, queries))
        known = [price for price in prices if price is not None]
        if sum(known) > self.max_gb * GB:
            raise WarehouseError(
                f"a build would read up to {sum(known) / GB:.1f} GB in BigQuery, and"
                f" AXD_BIGQUERY_MAX_GB allows {self.max_gb}: no query was run"
            )
        self._keep(Cost(at_most=sum(known), without_price=len(prices) - len(known)))

    def note(self, run_results: dict[str, Any]) -> None:
        """Ask Google what the run was billed. dbt does not know: of a check it reports the last
        query, which only counts what the one before has found.
        """
        cost = self._kept()
        if not cost:
            return
        run = run_results["metadata"]
        # The clock of this computer may be wrong, and the run has a name of its own.
        since = datetime.fromisoformat(run["invocation_started_at"]) - timedelta(hours=1)
        try:
            billed = self.bigquery.billed(run["invocation_id"], since)
        except BigQueryError as error:
            # The tables are made all the same.
            self._keep(cost.model_copy(update={"not_said": str(error)}))
        else:
            self._keep(cost.model_copy(update={"billed": cost.billed + billed}))

    def cost(self) -> str:
        cost = self._kept()
        if not cost:
            return ""
        billed = f"{cost.billed / GB:.1f} GB billed"
        if cost.not_said:
            billed = f"? GB billed ({cost.not_said})"
        unknown = f" (queries without a price: {cost.without_price})" if cost.without_price else ""
        return (
            f"{billed}, after dry runs said {cost.at_most / GB:.1f} at"
            f" most{unknown}; {self.max_gb} are allowed"
        )

    @property
    def _cost_file(self) -> Path:
        return self.target / "cost.json"

    def _keep(self, cost: Cost) -> None:
        self.target.mkdir(parents=True, exist_ok=True)
        self._cost_file.write_text(cost.model_dump_json(), "utf-8")

    def _kept(self) -> Cost | None:
        try:
            return Cost.model_validate_json(self._cost_file.read_bytes())
        except (FileNotFoundError, ValueError):
            return None

    # Reading ----------------------------------------------------------------------------------

    @contextmanager
    def read(
        self, *tables: str, only: Mapping[str, str] | None = None
    ) -> Iterator[duckdb.DuckDBPyConnection]:
        """These tables in the memory of this process, so that a reader's SQL is the same."""
        models = {
            node["name"]: node
            for node in self.manifest["nodes"].values()
            if node["resource_type"] == "model"
        }
        with ThreadPoolExecutor(JOBS) as pool:
            names = [_plain(models[table]["relation_name"]) for table in tables]
            found = list(pool.map(lambda name: self.bigquery.rows(name, only=only), names))
        with (
            errors_as_ours(),
            duckdb.connect(config={"memory_limit": self.memory_limit}) as connection,
        ):
            for table, rows in zip(tables, found, strict=True):
                columns = _as_agreed(rows.column_names, models[table]["columns"])
                connection.register("found", rows)
                # Names come from dbt's own description.
                made = f"create table {table} as select {columns} from found"  # noqa: S608
                connection.execute(made)
                connection.unregister("found")
            yield connection

    def first_rows(self, relation: str, count: int) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = self.bigquery.rows(_plain(relation), limit=count).to_pylist()
        return found


def _as_agreed(columns: Iterable[str], agreed: dict[str, dict[str, Any]]) -> str:
    """The columns, of the agreed type if there is one: in BigQuery it has more digits."""
    kinds = {name: column.get("data_type") for name, column in agreed.items()}
    return ", ".join(
        f"cast({name} as {kinds[name]}) as {name}" if kinds.get(name) else name for name in columns
    )


def _plain(relation: str) -> str:
    """The name of a table as Google's library takes it: dbt has every part in quotes."""
    return relation.replace("`", "")
