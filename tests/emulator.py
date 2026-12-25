"""BigQuery's emulator: enough of its API to load rows and to run a statement.

Google's client library is left out on purpose. With the emulator its calls for metadata hang, and
a Parquet file loaded through it stops the server.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import duckdb
import httpx

PROJECT = "axd-local"
TIMEOUT_S = 600
BATCH_ROWS = 500
# What each type of a DuckDB table is on BigQuery. A moment of AX has no zone, so it is a DATETIME.
TYPES = {
    "VARCHAR": "STRING",
    "BIGINT": "INT64",
    "INTEGER": "INT64",
    "DECIMAL(32,16)": "BIGNUMERIC",
    "TIMESTAMP": "DATETIME",
    "DATE": "DATE",
    "BOOLEAN": "BOOL",
}
# BigQuery negates a column, and the emulator has not learnt to: `-units` becomes `0 - units`.
NEGATED = re.compile(r"(?<=[(,\s])-(?=[A-Za-z_(])")


@dataclass(frozen=True)
class Emulator:
    """The emulator at an address such as http://127.0.0.1:9050."""

    address: str

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self.address}/bigquery/v2/projects/{PROJECT}/{path}"
        answer = httpx.request(method, url, json=body, timeout=TIMEOUT_S, trust_env=False)
        if answer.status_code != httpx.codes.OK:
            raise RuntimeError(f"{method} {path}: {answer.status_code} {answer.text[:2000]}")
        found: dict[str, Any] = answer.json() if answer.text else {}
        return found

    def make_dataset(self, name: str) -> None:
        """An empty dataset, whatever a run before this one has left."""
        existing = [entry["id"] for entry in self._call("GET", "datasets").get("datasets", [])]
        if name in existing:
            self._call("DELETE", f"datasets/{name}?deleteContents=true")
        reference = {"projectId": PROJECT, "datasetId": name}
        self._call("POST", "datasets", {"datasetReference": reference})

    def load(self, dataset: str, table: str, rows: duckdb.DuckDBPyRelation) -> None:
        """Make a table of these rows."""
        kinds = [TYPES[str(kind)] for kind in rows.types]
        fields = [
            {"name": name, "type": kind} for name, kind in zip(rows.columns, kinds, strict=True)
        ]
        reference = {"projectId": PROJECT, "datasetId": dataset, "tableId": table}
        self._call(
            "POST",
            f"datasets/{dataset}/tables",
            {"tableReference": reference, "schema": {"fields": fields}},
        )
        as_json = [
            {"json": dict(zip(rows.columns, map(_text, row), strict=True))}
            for row in rows.fetchall()
        ]
        for start in range(0, len(as_json), BATCH_ROWS):
            batch = {"rows": as_json[start : start + BATCH_ROWS]}
            answer = self._call("POST", f"datasets/{dataset}/tables/{table}/insertAll", batch)
            if answer.get("insertErrors"):
                raise RuntimeError(f"{dataset}.{table}: {answer['insertErrors'][:3]}")

    def run(self, statement: str) -> list[tuple[Any, ...]]:
        """Run a statement and return its rows, with every value as the text it is sent as."""
        body = {
            "query": NEGATED.sub("0 - ", statement),
            "useLegacySql": False,
            "maxResults": 1_000_000,
        }
        answer = self._call("POST", "queries", body)
        return [tuple(cell["v"] for cell in row["f"]) for row in answer.get("rows", [])]


def _text(value: object) -> object:
    if value is None or isinstance(value, int):
        return value
    if isinstance(value, datetime):
        return value.isoformat(sep="T")
    if isinstance(value, date):
        return value.isoformat()
    return format(value, "f") if isinstance(value, Decimal) else str(value)
