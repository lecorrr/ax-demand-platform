"""Data incidents: what the checks found, as troubles with an owner, a runbook and an end.

A failed check opens an incident, or adds a night to the one that is open. The night the check
passes again, the incident is resolved. While a critical one is open, nothing is published.

The book also says whether the last build came to its end. The two belong together: only a build
whose checks have written down here what they found may be published.
"""

import json
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import date, timedelta
from importlib.resources import files
from pathlib import Path

from axdemand.errors import QualityError
from axdemand.warehouse import Finding

MIGRATIONS = ("0001_incidents.sql", "0002_finished_build.sql", "0003_place_of_the_build.sql")
PIPELINE = "pipeline"
RETURN_WINDOW = timedelta(days=14)
LOCK_TIMEOUT_S = 10.0


@dataclass(frozen=True)
class Event:
    """One line of an incident's history."""

    night: date
    kind: str
    who: str
    note: str


@dataclass(frozen=True)
class Incident:
    """A trouble with the data."""

    id: int
    check: str
    is_critical: bool
    owner: str
    runbook: str
    first_night: date
    last_night: date
    nights: int
    failures: int
    message: str
    sample: list[dict[str, str]]
    returned_after: int | None
    resolved_night: date | None

    @property
    def is_open(self) -> bool:
        return self.resolved_night is None


class Incidents:
    """The incident book, a SQLite file, about the tables of one warehouse."""

    def __init__(self, path: Path, place: str) -> None:
        self._path = path
        self._place = place

    @contextmanager
    def _change(self) -> Iterator[sqlite3.Connection]:
        """One transaction. It is written as a whole or not at all."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        try:
            # Closing takes back a transaction that did not come to its end.
            with closing(
                sqlite3.connect(self._path, timeout=LOCK_TIMEOUT_S, isolation_level=None)
            ) as connection:
                connection.row_factory = sqlite3.Row
                connection.execute("pragma foreign_keys = on")
                _migrate(connection)
                connection.execute("begin immediate")
                yield connection
                connection.execute("commit")
        except (sqlite3.IntegrityError, sqlite3.ProgrammingError):
            raise  # a mistake in this code, not in the file
        except sqlite3.DatabaseError as error:
            raise QualityError(f"the incident book {self._path} cannot be used: {error}") from error

    # The build the incidents are about ---------------------------------------------------------

    @property
    def built_on(self) -> date | None:
        """The night all tables are of, or None while they may be of two."""
        with self._change() as connection:
            row = connection.execute(
                "select night from finished_build where place = ?", (self._place,)
            ).fetchone()
        return date.fromisoformat(row["night"]) if row else None

    def begin_build(self) -> None:
        """From here on the tables may be of two nights, whatever becomes of this process."""
        with self._change() as connection:
            connection.execute("delete from finished_build")

    def end_build(self, night: date) -> None:
        """Every table is of this night, and what every check found is in here."""
        with self._change() as connection:
            connection.execute(
                "insert or replace into finished_build (only_one, night, place) values (1, ?, ?)",
                (night.isoformat(), self._place),
            )

    # The incidents ------------------------------------------------------------------------------

    def record(self, night: date, findings: Iterable[Finding]) -> list[Incident]:
        """Take in what the checks found on a night. Returns the incidents that are open now.

        Taking in the same night again changes nothing, so a repeated run does not count twice.
        """
        with self._change() as connection:
            for finding in findings:
                if finding.passed:
                    self._close(connection, finding.check, night)
                else:
                    self._open_or_repeat(connection, finding, night)
            return _read(connection, "where resolved_night is null order by is_critical desc, id")

    def _close(self, connection: sqlite3.Connection, check: str, night: date) -> None:
        for incident in _read(
            connection, "where check_name = ? and resolved_night is null", (check,)
        ):
            _resolve(connection, incident.id, night, PIPELINE, "the check passes again")

    def _open_or_repeat(
        self, connection: sqlite3.Connection, finding: Finding, night: date
    ) -> None:
        seen = _read(connection, "where check_name = ? order by id desc limit 1", (finding.check,))
        last = seen[0] if seen else None
        values = (
            finding.is_critical, finding.owner, finding.runbook, finding.failures, finding.message,
            json.dumps(finding.sample),
        )  # fmt: skip
        if last is not None and last.is_open:
            is_new_night = night > last.last_night
            connection.execute(
                "update incidents set is_critical = ?, owner = ?, runbook = ?, failures = ?,"
                " message = ?, sample = ?, last_night = max(last_night, ?), nights = nights + ?"
                " where id = ?",
                (*values, night.isoformat(), int(is_new_night), last.id),
            )
            if is_new_night:
                _write(connection, last.id, Event(night, "seen again", PIPELINE, finding.message))
            return
        returned_after = (
            last.id
            if last is not None
            and last.resolved_night is not None
            and night - last.resolved_night <= RETURN_WINDOW
            else None
        )
        ((number,),) = connection.execute(
            "insert into incidents (is_critical, owner, runbook, failures, message, sample,"
            " check_name, first_night, last_night, nights, returned_after)"
            " values (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?) returning id",
            (*values, finding.check, night.isoformat(), night.isoformat(), returned_after),
        ).fetchall()
        _write(connection, number, Event(night, "opened", PIPELINE, finding.message))

    def open(self) -> list[Incident]:
        """The incidents nobody has resolved, critical ones first."""
        with self._change() as connection:
            return _read(connection, "where resolved_night is null order by is_critical desc, id")

    def all(self) -> list[Incident]:
        """Every incident there has been, newest first."""
        with self._change() as connection:
            return _read(connection, "order by id desc")

    def get(self, number: int) -> tuple[Incident, list[Event]]:
        """One incident and its history."""
        with self._change() as connection:
            incident = _one(connection, number)
            rows = connection.execute(
                "select night, kind, who, note from incident_events where incident_id = ?"
                " order by id",
                (number,),
            ).fetchall()
        events = [
            Event(date.fromisoformat(row["night"]), row["kind"], row["who"], row["note"])
            for row in rows
        ]
        return incident, events

    def acknowledge(self, number: int, night: date, who: str, note: str) -> None:
        """Somebody looks into it. The incident stays open, and still blocks if it is critical."""
        with self._change() as connection:
            _require_open(_one(connection, number))
            _write(connection, number, Event(night, "acknowledged", who, note))

    def resolve(self, number: int, night: date, who: str, note: str) -> None:
        """Close it by hand, with the reason. If the check fails again, it comes back."""
        with self._change() as connection:
            _require_open(_one(connection, number))
            _resolve(connection, number, night, who, note)


def _migrate(connection: sqlite3.Connection) -> None:
    """Bring the file's schema up to date. Two processes that start together do not both do it."""
    if _version(connection) == len(MIGRATIONS):
        return
    if _version(connection) > len(MIGRATIONS):
        raise QualityError("the incident book was written by a newer version of this code")
    connection.execute("begin immediate")
    for number, name in enumerate(MIGRATIONS[_version(connection) :], start=_version(connection)):
        for statement in _statements(files(__package__).joinpath(name).read_text("utf-8")):
            connection.execute(statement)
        connection.execute(f"pragma user_version = {number + 1}")
    connection.execute("commit")


def _version(connection: sqlite3.Connection) -> int:
    return int(connection.execute("pragma user_version").fetchone()[0])


def _statements(script: str) -> Iterator[str]:
    statement = ""
    for line in script.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            yield statement
            statement = ""


def _read(
    connection: sqlite3.Connection, condition: str, values: tuple[object, ...] = ()
) -> list[Incident]:
    # The condition is one of the constants above; what comes from outside is in `values`.
    rows = connection.execute(f"select * from incidents {condition}", values).fetchall()  # noqa: S608
    return [
        Incident(
            id=row["id"],
            check=row["check_name"],
            is_critical=bool(row["is_critical"]),
            owner=row["owner"],
            runbook=row["runbook"],
            first_night=date.fromisoformat(row["first_night"]),
            last_night=date.fromisoformat(row["last_night"]),
            nights=row["nights"],
            failures=row["failures"],
            message=row["message"],
            sample=json.loads(row["sample"]),
            returned_after=row["returned_after"],
            resolved_night=(
                date.fromisoformat(row["resolved_night"]) if row["resolved_night"] else None
            ),
        )
        for row in rows
    ]


def _one(connection: sqlite3.Connection, number: int) -> Incident:
    found = _read(connection, "where id = ?", (number,))
    if not found:
        raise QualityError(f"there is no incident {number}")
    return found[0]


def _require_open(incident: Incident) -> None:
    if not incident.is_open:
        raise QualityError(
            f"incident {incident.id} was already resolved on {incident.resolved_night}"
        )


def _resolve(connection: sqlite3.Connection, number: int, night: date, who: str, note: str) -> None:
    connection.execute(
        "update incidents set resolved_night = max(first_night, ?) where id = ?",
        (night.isoformat(), number),
    )
    _write(connection, number, Event(night, "resolved", who, note))


def _write(connection: sqlite3.Connection, number: int, event: Event) -> None:
    connection.execute(
        "insert into incident_events (incident_id, night, kind, who, note) values (?, ?, ?, ?, ?)",
        (number, event.night.isoformat(), event.kind, event.who, event.note),
    )
