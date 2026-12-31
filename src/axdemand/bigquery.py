"""BigQuery beside dbt: landed files go in, queries are priced, rows come out.

dbt makes the tables of the models over a connection of its own. Of what is done here Google bills
nothing but the queries for the rows of one item: loading files, a dry run and handing out a whole
table are free.
"""

from collections.abc import Iterator, Mapping
from concurrent.futures import TimeoutError as TookTooLong
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from functools import cached_property
from typing import TYPE_CHECKING, Protocol

import pyarrow as pa

from axdemand.errors import BigQueryError, WarehouseError
from axdemand.google_account import ANY_SERVICE, credentials_for, in_one_line

if TYPE_CHECKING:
    from google.cloud import bigquery

JOB_TIMEOUT_S = 900
# What a query is billed for each table it reads, however little it reads of it.
LEAST_PER_TABLE = 10 * 2**20
OWNER = "data_folder"
# dbt puts the name of its run on every query, as a label.
RUN = "dbt_invocation_id"
KINDS = {
    pa.string(): "STRING",
    pa.int32(): "INT64",
    pa.int64(): "INT64",
    pa.date32(): "DATE",
    # AX and the carrier keep a moment without its zone, and so does a DATETIME.
    pa.timestamp("us"): "DATETIME",
    # AX has sixteen decimals, and a NUMERIC has room for nine.
    pa.decimal128(32, 16): "BIGNUMERIC",
}


class BigQuery(Protocol):
    """What the warehouse needs of BigQuery. A table is named PROJECT.DATASET.TABLE."""

    def claim(self, table: str, owner: str) -> None:
        """Make a table that says whose the tables beside it are. Whoever comes first has them.

        Raises WarehouseError if somebody else does.
        """

    def load(self, table: str, schema: pa.Schema, files: Mapping[str, int], day: str) -> None:
        """Put what the files hold, and nothing else, into a table with a partition for each `day`.

        `files` says of each how many rows it has. The table changes at one moment, or not at all.
        Raises BigQueryError if it does not have all these rows then.
        """

    def price(self, sql: str) -> int | None:
        """The most bytes a query can be billed for, or None if it reads what is not there yet: a
        table before the first build, a column after a model got a new one.
        """

    def billed(self, run: str, since: datetime) -> int:
        """What Google bills for all queries of a run of dbt that began after `since`, in bytes."""

    def has(self, table: str) -> bool: ...

    def rows(
        self, table: str, *, only: Mapping[str, str] | None = None, limit: int | None = None
    ) -> pa.Table:
        """The rows of a table, or the first few. Raises BigQueryError if some of them do not come.

        Where a table has the columns in `only`, it is the rows with these values. A column that it
        does not have leaves nothing out.
        """


@dataclass(frozen=True)
class GoogleBigQuery:
    """BigQuery itself, in one project and one place, asked as one account."""

    project: str
    location: str
    # What one query can be billed for. BigQuery refuses a larger one before it runs.
    max_bytes: int
    account: str = ""

    @cached_property
    def _client(self) -> "bigquery.Client":
        """Google's library, which not every installation has: it comes with dbt's for BigQuery."""
        try:
            from google.cloud import bigquery
        except ImportError as error:
            raise BigQueryError(
                "the packages for BigQuery are not installed: uv sync --group bigquery"
            ) from error
        with self._errors_as_ours("signing in"):
            return bigquery.Client(
                project=self.project,
                location=self.location,
                credentials=credentials_for(self.account, ANY_SERVICE),
            )

    def claim(self, table: str, owner: str) -> None:
        from google.api_core.exceptions import Conflict
        from google.cloud import bigquery

        mark = bigquery.Table(table, schema=[bigquery.SchemaField(OWNER, "STRING")])
        mark.labels = {OWNER: owner}
        with self._errors_as_ours(table):
            try:
                self._client.create_table(mark)
            except Conflict:
                found = self._client.get_table(table).labels.get(OWNER)
                if found != owner:
                    raise WarehouseError(
                        f"the tables beside {table} are built from another data folder, whose"
                        " incidents are not known here. Choose another AXD_BIGQUERY_DATASET, or"
                        " delete that table if the other folder is gone."
                    ) from None

    def load(self, table: str, schema: pa.Schema, files: Mapping[str, int], day: str) -> None:
        from google.cloud import bigquery

        config = bigquery.LoadJobConfig(
            source_format=bigquery.SourceFormat.PARQUET,
            write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
            schema=[bigquery.SchemaField(field.name, KINDS[field.type]) for field in schema],
            time_partitioning=bigquery.TimePartitioning(field=day),
            # What nobody waits for any more must not change the table later.
            job_timeout_ms=JOB_TIMEOUT_S * 1000,
        )
        with self._errors_as_ours(table):
            job = self._client.load_table_from_uri(list(files), table, job_config=config)
            job.result(timeout=JOB_TIMEOUT_S)
        # Google has called a load a success although one of the files was not there.
        rows, expected = int(job.output_rows or 0), sum(files.values())
        if rows != expected:
            raise BigQueryError(
                f"BigQuery, {table}: took {rows} rows instead of {expected}, from"
                f" {job.input_files} of {len(files)} files"
            )

    def price(self, sql: str) -> int | None:
        from google.api_core.exceptions import BadRequest, NotFound
        from google.cloud import bigquery

        config = bigquery.QueryJobConfig(dry_run=True, use_query_cache=False)
        with self._errors_as_ours("a dry run"):
            try:
                job = self._client.query(sql, job_config=config)
            except (NotFound, BadRequest):
                return None
        return int(job.total_bytes_processed) + LEAST_PER_TABLE * len(job.referenced_tables)

    def billed(self, run: str, since: datetime) -> int:
        from google.cloud import bigquery

        # Whoever may run queries may also list the ones it has run.
        with self._errors_as_ours("what was billed"):
            return sum(
                job.total_bytes_billed or 0
                for job in self._client.list_jobs(min_creation_time=since, page_size=1000)
                if isinstance(job, bigquery.QueryJob) and job.labels.get(RUN) == run
            )

    def has(self, table: str) -> bool:
        from google.api_core.exceptions import NotFound

        with self._errors_as_ours(table):
            try:
                self._client.get_table(table)
            except NotFound:
                return False
        return True

    def rows(
        self, table: str, *, only: Mapping[str, str] | None = None, limit: int | None = None
    ) -> pa.Table:
        from google.cloud import bigquery

        with self._errors_as_ours(table):
            found = self._client.get_table(table)
            wanted = {
                name: value
                for name, value in (only or {}).items()
                if name in {column.name for column in found.schema}
            }
            if found.table_type == "TABLE" and not wanted:
                rows = self._client.list_rows(found, max_results=limit)
            else:
                # Names come from dbt's own description and from us, and values go as parameters.
                condition = " and ".join(f"{name} = @{name}" for name in wanted) or "true"
                config = bigquery.QueryJobConfig(
                    query_parameters=[
                        bigquery.ScalarQueryParameter(name, "STRING", value)
                        for name, value in wanted.items()
                    ],
                    maximum_bytes_billed=self.max_bytes,
                )
                sql = f"select * from `{table}` where {condition}"  # noqa: S608
                rows = self._client.query_and_wait(sql, job_config=config, max_results=limit)
            found_rows: pa.Table = rows.to_arrow(create_bqstorage_client=False)
        if limit is None and found_rows.num_rows != rows.total_rows:
            raise BigQueryError(
                f"BigQuery, {table}: handed out {found_rows.num_rows} of {rows.total_rows} rows"
            )
        return found_rows.slice(0, limit)

    @contextmanager
    def _errors_as_ours(self, what: str) -> Iterator[None]:
        from google.api_core.exceptions import GoogleAPIError
        from google.auth.exceptions import GoogleAuthError

        try:
            yield
        except (GoogleAPIError, GoogleAuthError, TookTooLong, OSError) as error:
            raise BigQueryError(f"BigQuery, {what}: {in_one_line(error)}") from error
