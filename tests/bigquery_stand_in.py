"""BigQuery for the tests: its emulator, and in front of it what the emulator does not know.

dbt and Google's library talk to it over HTTP as they do to BigQuery, so none of our code can tell
the difference. The emulator reads SQL with the parser that Google publishes, and works it out. What
is added is what Google documents and the emulator lacks: a token for whoever asks, files loaded out
of a bucket, what a query reads, and a few fields of an answer that dbt looks at.
"""

import json
import re
import threading
import time
from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pyarrow as pa
import pyarrow.parquet as pq

from axdemand.errors import BucketError
from axdemand.google_account import ANY_SERVICE

PROJECT = "axd-local"
TIMEOUT_S = 600
BATCH_ROWS = 500
MEGABYTE = 2**20
# What a row counts for in a price. The emulator does not know how large its tables are.
BYTES_OF_A_ROW = 100
# BigQuery negates a column, and the emulator has not learnt to: `-units` becomes `0 - units`.
NEGATED = re.compile(r"(?<=[(,\s])-(?=[A-Za-z_(])")
TABLE = re.compile(r"`?([\w-]+)`?\.`?(\w+)`?\.`?(\w+)`?")
MADE = re.compile(r"^create or replace table\s+" + TABLE.pattern, re.IGNORECASE)
COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
# The emulator casts to a type that says how many digits it has, as the parser would let it.
CAST_TO_DIGITS = re.compile(r"\bas\s+(big)?(numeric|decimal)\s*\(", re.IGNORECASE)
# What a statement is called by its first words.
STATEMENTS = {
    "create or replace table": "CREATE_TABLE_AS_SELECT",
    "create or replace view": "CREATE_VIEW",
    "create schema": "CREATE_SCHEMA",
    "alter table": "ALTER_TABLE",
    "drop table": "DROP_TABLE",
}
# Or BigQuery would read CSV, or add to what is there.
LOAD = {"sourceFormat": "PARQUET", "writeDisposition": "WRITE_TRUNCATE"}

Json = dict[str, Any]


@dataclass(frozen=True)
class Answer:
    status: int
    content: Json
    headers: dict[str, str] = field(default_factory=dict)


class StandIn:
    """BigQuery at an address of this machine, for as long as the `with` block lasts."""

    def __init__(self, emulator: str, fetch: Callable[[str], bytes]) -> None:
        self._emulator = emulator
        # What is at a gs:// address.
        self._fetch = fetch
        # What was answered about a job, by its name and by who asks: `jobs` or `queries`.
        self._jobs: dict[str, dict[str, Answer]] = {}
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _handler_of(self))
        self.address = f"http://127.0.0.1:{self._server.server_port}"

    def __enter__(self) -> "StandIn":
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        self._server.shutdown()
        self._server.server_close()

    def make_dataset(self, name: str) -> None:
        """An empty dataset, whatever a run before this one has left."""
        datasets = self.ask("GET", f"{self._path()}/datasets").content.get("datasets", [])
        if name in [entry["datasetReference"]["datasetId"] for entry in datasets]:
            self.ask("DELETE", f"{self._path()}/datasets/{name}?deleteContents=true")
        reference = {"projectId": PROJECT, "datasetId": name}
        self.ask("POST", f"{self._path()}/datasets", {"datasetReference": reference})

    def sign_in(self, folder: Path) -> dict[str, str]:
        """The environment in which Google's library asks here, as nobody in particular."""
        token, account = folder / "token", folder / "account.json"
        token.write_text("nobody", "utf-8")
        account.write_text(
            json.dumps(
                {
                    "type": "external_account",
                    "audience": "//iam.googleapis.com/nobody",
                    "subject_token_type": "urn:ietf:params:oauth:token-type:jwt",
                    "token_url": f"{self.address}/token",
                    "credential_source": {"file": str(token)},
                }
            ),
            "utf-8",
        )
        return {
            "BIGQUERY_EMULATOR_HOST": self.address,
            "GOOGLE_APPLICATION_CREDENTIALS": str(account),
            "GOOGLE_CLOUD_PROJECT": PROJECT,
        }

    def ask(self, method: str, url: str, body: Json | bytes | None = None) -> Answer:
        """Ask the emulator, and say so when it fails."""
        content = json.dumps(body).encode() if isinstance(body, dict) else body
        answer = httpx.request(
            method,
            self._emulator + url,
            content=content,
            headers={"Content-Type": "application/json"},
            timeout=TIMEOUT_S,
            trust_env=False,
        )
        return Answer(
            answer.status_code,
            answer.json() if answer.text.startswith("{") else {},
            # Where the next part of a file goes: here, and not past here.
            {
                name: value.replace(self._emulator, self.address)
                for name, value in answer.headers.items()
                if name.lower() == "location"
            },
        )

    # What BigQuery does ------------------------------------------------------------------------

    def answer(self, method: str, url: str, body: bytes) -> Answer:
        path, asked_for = urlsplit(url).path, parse_qs(urlsplit(url).query)
        if method == "GET" and path == f"{self._path()}/jobs":
            return self._jobs_since(int(asked_for.get("minCreationTime", ["0"])[0]))
        known = _token(body) if path == "/token" else self._known(path)
        if known:
            return known
        if not body.startswith(b"{"):
            return self.ask(method, url, body)
        asked = json.loads(body)
        load = asked.get("configuration", {}).get("load", {})
        if "sourceUris" in load:
            return Answer(200, self._load(asked))
        if load:
            # dbt brings its seeds like this.
            load.setdefault("sourceFormat", "CSV")
            for column in load["schema"]["fields"]:
                column["type"] = column["type"].upper()
        query = asked.get("configuration", {}).get("query", asked)
        if "query" not in query:
            return self._as_bigquery_says_it(self.ask(method, url, asked))
        query["query"] = NEGATED.sub("0 - ", query["query"])
        answer = self._as_bigquery_says_it(self.ask(method, url, asked))
        self._take_over(answer)
        return answer

    def _known(self, path: str) -> Answer | None:
        """What the emulator need not be asked, or would never answer."""
        if path.endswith("/routines"):
            return Answer(200, {})
        *_, about, name = path.split("/")
        return self._jobs.get(name, {}).get(about)

    def _jobs_since(self, created_ms: int) -> Answer:
        jobs = [answers["jobs"].content for answers in self._jobs.values()]
        return Answer(
            200,
            {"jobs": [job for job in jobs if int(job["statistics"]["creationTime"]) >= created_ms]},
        )

    def _take_over(self, answer: Answer) -> None:
        """Keep what a query found. The emulator reads all that it keeps again at every request."""
        name = answer.content.get("jobReference", {}).get("jobId")
        if name:
            found = self._as_bigquery_says_it(self.ask("GET", f"{self._path()}/queries/{name}"))
            if "configuration" not in answer.content:
                # The short way to ask is answered with the rows, and not with the job.
                answer = self._as_bigquery_says_it(self.ask("GET", f"{self._path()}/jobs/{name}"))
            self._jobs[name] = {"jobs": answer, "queries": found}
            self.ask("DELETE", f"{self._path()}/jobs/{name}/delete")

    def _as_bigquery_says_it(self, answer: Answer) -> Answer:
        """The emulator calls every mistake its own, and Google's library then asks for minutes."""
        job = answer.content
        if answer.status >= httpx.codes.INTERNAL_SERVER_ERROR:
            return _refusal(400, "invalid", job.get("error", {}).get("message", "no answer"))
        sql = job.get("configuration", {}).get("query", {}).get("query")
        if sql is None:
            return answer
        wrong = job.get("status", {}).get("errorResult", {})
        if CAST_TO_DIGITS.search(sql):
            wrong = {"message": "Parameterized types are not allowed in CAST expressions."}
            job["status"] = {"state": "DONE", "errorResult": wrong}
        if wrong and job["configuration"].get("dryRun"):
            is_missing = "Table not found" in wrong["message"]
            how = (404, "notFound") if is_missing else (400, "invalidQuery")
            return _refusal(*how, wrong["message"])
        if wrong:
            wrong["reason"] = "invalidQuery"
        words = " ".join(COMMENT.sub("", sql).split())
        made = MADE.match(words)
        read = {names for names in TABLE.findall(words) if not made or names != made.groups()}
        statistics = job.setdefault("statistics", {})
        # In seconds, and BigQuery counts milliseconds.
        statistics["creationTime"] = f"{statistics.get('creationTime', 0)}000"
        about = statistics.setdefault("query", {})
        kind = (name for start, name in STATEMENTS.items() if words.lower().startswith(start))
        about["statementType"] = next(kind, "SELECT")
        about["referencedTables"] = [_reference(names) for names in sorted(read)]
        about["totalBytesProcessed"] = str(sum(map(self._bytes_of, read)))
        about["totalBytesBilled"] = str(10 * MEGABYTE * len(read))
        if made:
            job["configuration"]["query"]["destinationTable"] = _reference(made.groups())
        return Answer(answer.status, job)

    def _bytes_of(self, names: tuple[str, ...]) -> int:
        _, dataset, table = names
        found = self.ask("GET", f"{self._path()}/datasets/{dataset}/tables/{table}").content
        return int(found.get("numRows", 0)) * BYTES_OF_A_ROW

    # Loading files -----------------------------------------------------------------------------

    def _load(self, job: Json) -> Json:
        """A load job, done before it is answered. If a file does not fit, nothing has changed."""
        load = job["configuration"]["load"]
        if not load.items() >= LOAD.items():
            raise NotImplementedError(f"a load without {LOAD}")
        about: Json = {"creationTime": str(time.time_ns() // 10**6)}
        done = {**job, "kind": "bigquery#job", "status": {"state": "DONE"}, "statistics": about}
        try:
            _check(load)
            files = self._found(load["sourceUris"])
            rows = _rows_of(files, load["schema"])
        except (OSError, ValueError) as error:
            done["status"]["errorResult"] = {"reason": "invalid", "message": str(error)}
        else:
            self._replace(load["destinationTable"], load["schema"], rows)
            about["load"] = {"inputFiles": str(len(files)), "outputRows": str(len(rows))}
        self._jobs[job["jobReference"]["jobId"]] = {"jobs": Answer(200, done)}
        return done

    def _found(self, uris: list[str]) -> list[tuple[str, bytes]]:
        """BigQuery refuses a list with a file that is not there, or passes over it in silence."""
        found = []
        for uri in uris:
            with suppress(BucketError):
                found.append((uri, self._fetch(uri)))
        return found

    def _replace(self, reference: Json, schema: Json, rows: list[Json]) -> None:
        tables = f"{self._path()}/datasets/{reference['datasetId']}/tables"
        table = f"{tables}/{reference['tableId']}"
        self.ask("DELETE", table)
        self.ask("POST", tables, {"tableReference": reference, "schema": schema})
        for start in range(0, len(rows), BATCH_ROWS):
            batch = [{"json": row} for row in rows[start : start + BATCH_ROWS]]
            answer = self.ask("POST", f"{table}/insertAll", {"rows": batch})
            if answer.status != httpx.codes.OK or answer.content.get("insertErrors"):
                raise RuntimeError(f"{reference['tableId']}: {answer.content}")

    @staticmethod
    def _path() -> str:
        return f"/bigquery/v2/projects/{PROJECT}"


def _handler_of(stand_in: StandIn) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _answer(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            try:
                answer = stand_in.answer(self.command, self.path, body)
            except Exception as error:  # noqa: BLE001  # whoever asked is told, and does not wait
                answer = _refusal(400, "invalid", f"the stand-in: {error!r}")
            content = json.dumps(answer.content).encode()
            self.send_response(answer.status)
            for name, value in answer.headers.items():
                self.send_header(name, value)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _answer

        def log_message(self, *_: object) -> None: ...

    return Handler


def _token(asked: bytes) -> Answer:
    """What a plain login is good for: all of Google Cloud, and nothing of Google Drive."""
    if parse_qs(asked.decode()).get("scope") != [ANY_SERVICE]:
        return Answer(400, {"error": "invalid_scope"})
    return Answer(200, {"access_token": "none", "expires_in": 3600, "token_type": "Bearer"})


def _refusal(status: int, reason: str, message: str) -> Answer:
    said = {"reason": reason, "message": message}
    return Answer(status, {"error": {"code": status, "message": message, "errors": [said]}})


def _reference(names: Iterable[str]) -> dict[str, str]:
    return dict(zip(("projectId", "datasetId", "tableId"), names, strict=True))


def _check(load: Json) -> None:
    """What BigQuery refuses before it looks at a file."""
    if "schema" in load and "decimalTargetTypes" in load:
        raise ValueError("Cannot specify both decimal target types and schema.")


def _rows_of(files: list[tuple[str, bytes]], schema: Json) -> list[Json]:
    """The rows of all files. A column that a file does not have is empty in its rows."""
    kinds = {column["name"]: column["type"] for column in schema["fields"]}
    rows = []
    for uri, content in files:
        table = pq.read_table(pa.BufferReader(content))
        for column in table.schema:
            if not _fits(column.type, kinds.get(column.name)):
                raise ValueError(f"{uri}: {column.name} is {column.type}, not as in {kinds}")
        rows += [{name: _text(row.get(name)) for name in kinds} for row in table.to_pylist()]
    return rows


def _fits(found: pa.DataType, kind: str | None) -> bool:
    """Whether BigQuery takes a column of a Parquet file for this type."""
    if pa.types.is_decimal(found):
        # NUMERIC has 29 digits before the point and 9 after it.
        is_small = found.scale <= 9 and found.precision - found.scale <= 29
        return kind == "BIGNUMERIC" or (kind == "NUMERIC" and is_small)
    if pa.types.is_timestamp(found):
        return kind == ("DATETIME" if found.tz is None else "TIMESTAMP")
    expected = {pa.string(): "STRING", pa.int32(): "INT64", pa.int64(): "INT64"}
    return kind == {**expected, pa.date32(): "DATE", pa.bool_(): "BOOL"}.get(found)


def _text(value: object) -> object:
    if value is None or isinstance(value, int):
        return value
    if isinstance(value, datetime):
        return value.isoformat(sep="T")
    if isinstance(value, date):
        return value.isoformat()
    return format(value, "f") if isinstance(value, Decimal) else str(value)
