"""The incident book: a trouble opens once, counts its nights, and ends when its check passes."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import date, timedelta
from importlib.resources import files
from pathlib import Path

import pytest
from support import Chain

from axdemand.errors import DatasetError, LandingError, QualityError
from axdemand.quality import MIGRATIONS, Event, Incidents
from axdemand.quality.steps import BUILD, FORECAST, TRAIN
from axdemand.warehouse import Finding

MONDAY = date(2026, 3, 2)

FAILED = Finding(
    check="restored_stock_matches_ax",
    is_critical=True,
    passed=False,
    owner="demand_data",
    runbook="stock-differs-from-ax",
    failures=3,
    message="3 rows break this rule",
    sample=[{"location_id": "S001", "item_id": "TVS-00001", "difference": "3"}],
)
PASSED = replace(FAILED, passed=True, failures=0, message="", sample=[])


@pytest.fixture
def book(tmp_path: Path) -> Incidents:
    return Incidents(tmp_path / "data" / "incidents.db", "warehouse.duckdb")


def nights(count: int) -> list[date]:
    return [MONDAY + timedelta(days=number) for number in range(count)]


def test_a_failed_check_opens_an_incident_with_what_it_found(book: Incidents) -> None:
    (incident,) = book.record(MONDAY, [FAILED])
    assert incident.is_open
    assert (incident.check, incident.owner, incident.runbook) == (
        "restored_stock_matches_ax",
        "demand_data",
        "stock-differs-from-ax",
    )
    assert incident.sample == FAILED.sample


def test_a_check_that_keeps_failing_is_one_incident_that_gets_older(book: Incidents) -> None:
    for number, night in enumerate(nights(3)):
        book.record(night, [replace(FAILED, failures=number + 1)])
    (incident,) = book.open()
    assert (incident.first_night, incident.last_night) == (MONDAY, MONDAY + timedelta(days=2))
    assert (incident.nights, incident.failures) == (3, 3)


def test_running_a_night_again_does_not_count_it_twice(book: Incidents) -> None:
    book.record(MONDAY, [FAILED])
    book.record(MONDAY, [FAILED])
    (incident,) = book.open()
    assert incident.nights == 1
    assert [event.kind for event in book.get(incident.id)[1]] == ["opened"]


def test_an_incident_ends_on_the_night_its_check_passes(book: Incidents) -> None:
    first, second = nights(2)
    book.record(first, [FAILED])
    assert book.record(second, [PASSED]) == []
    (incident,) = book.all()
    assert incident.resolved_night == second
    assert book.get(incident.id)[1] == [
        Event(first, "opened", "pipeline", "3 rows break this rule"),
        Event(second, "resolved", "pipeline", "the check passes again"),
    ]


def test_a_check_that_did_not_run_changes_nothing(book: Incidents) -> None:
    first, second = nights(2)
    book.record(first, [FAILED])
    (incident,) = book.record(second, [])
    assert incident.is_open
    assert incident.last_night == first


@pytest.mark.parametrize(("days_apart", "is_return"), [(14, True), (15, False)])
def test_a_trouble_that_is_back_within_two_weeks_names_the_one_before(
    book: Incidents, days_apart: int, is_return: bool
) -> None:
    ended = MONDAY + timedelta(days=1)
    book.record(MONDAY, [FAILED])
    book.record(ended, [PASSED])
    (incident,) = book.record(ended + timedelta(days=days_apart), [FAILED])
    assert incident.returned_after == (1 if is_return else None)


def test_open_incidents_begin_with_the_critical_and_all_of_them_with_the_newest(
    book: Incidents,
) -> None:
    warning = replace(FAILED, check="stock_is_not_negative", is_critical=False)
    book.record(MONDAY, [warning, FAILED, replace(warning, check="sold_items_are_listed")])
    assert [incident.id for incident in book.open()] == [2, 1, 3]
    assert [incident.id for incident in book.all()] == [3, 2, 1]


def test_somebody_says_that_they_look_into_it_and_it_stays_open(book: Incidents) -> None:
    book.record(MONDAY, [FAILED])
    book.acknowledge(1, MONDAY, "olena", "asked the back office")
    incident, events = book.get(1)
    assert incident.is_open
    assert (events[-1].kind, events[-1].who, events[-1].note) == (
        "acknowledged",
        "olena",
        "asked the back office",
    )


def test_an_incident_is_closed_by_hand_once(book: Incidents) -> None:
    book.record(MONDAY, [FAILED])
    book.resolve(1, MONDAY, "olena", "the check was wrong")
    assert book.open() == []
    with pytest.raises(QualityError, match="incident 1 was already resolved on 2026-03-02"):
        book.resolve(1, MONDAY, "olena", "again")
    with pytest.raises(QualityError, match="incident 1 was already resolved on 2026-03-02"):
        book.acknowledge(1, MONDAY, "olena", "again")


def test_a_number_nobody_has_given_is_an_error(book: Incidents) -> None:
    with pytest.raises(QualityError, match="there is no incident 7"):
        book.get(7)


def test_nothing_is_written_when_one_finding_cannot_be(book: Incidents) -> None:
    broken = replace(FAILED, check="another", owner=None)  # type: ignore[arg-type]
    with pytest.raises(sqlite3.IntegrityError):
        book.record(MONDAY, [FAILED, broken])
    assert book.all() == []


def test_runs_that_start_together_write_one_incident(book: Incidents) -> None:
    with ThreadPoolExecutor(8) as pool:
        for done in [pool.submit(book.record, MONDAY, [FAILED]) for _ in range(40)]:
            done.result()
    (incident,) = book.all()
    assert incident.nights == 1


def test_the_file_itself_refuses_a_second_open_incident_of_one_check(
    book: Incidents, tmp_path: Path
) -> None:
    book.record(MONDAY, [FAILED])
    with (
        closing(sqlite3.connect(tmp_path / "data" / "incidents.db")) as connection,
        pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"),
    ):
        connection.execute(
            "insert into incidents (check_name, is_critical, owner, runbook, first_night,"
            " last_night, nights, failures, message, sample)"
            " select check_name, is_critical, owner, runbook, first_night, last_night, nights,"
            " failures, message, sample from incidents"
        )


def test_a_file_that_newer_code_wrote_is_left_alone(book: Incidents, tmp_path: Path) -> None:
    book.record(MONDAY, [FAILED])
    with closing(sqlite3.connect(tmp_path / "data" / "incidents.db")) as connection:
        connection.execute("pragma user_version = 99")
    with pytest.raises(QualityError, match=r"^the incident book was written by a newer"):
        book.open()


# What blocks -----------------------------------------------------------------------------------


def test_a_build_says_nothing_of_the_tables_in_another_place(tmp_path: Path) -> None:
    """A folder can go over from DuckDB to BigQuery, and back to a file that is weeks old."""
    file = tmp_path / "incidents.db"
    here, there = Incidents(file, "warehouse.duckdb"), Incidents(file, "chain.axdemand in BigQuery")
    here.end_build(MONDAY)
    assert (here.built_on, there.built_on) == (MONDAY, None)
    there.begin_build()
    there.end_build(MONDAY)
    assert (here.built_on, there.built_on) == (None, MONDAY)


def test_a_book_from_before_bigquery_is_about_the_tables_in_duckdb(tmp_path: Path) -> None:
    file = tmp_path / "incidents.db"
    with closing(sqlite3.connect(file)) as connection:
        for number, name in enumerate(MIGRATIONS[:2], start=1):
            sql = files("axdemand.quality").joinpath(name).read_text("utf-8")
            connection.executescript(f"{sql}; pragma user_version = {number}")
        connection.execute("insert into finished_build values (1, '2026-03-02')")
        connection.commit()
    assert Incidents(file, "warehouse.duckdb").built_on == MONDAY
    assert Incidents(file, "chain.axdemand in BigQuery").built_on is None


def test_a_book_that_was_begun_anew_lets_nothing_be_published(chain: Chain) -> None:
    """It does not know what the checks have found in the tables that are there."""
    platform = chain.platform
    platform.incidents.begin_build()
    platform.incidents.record(platform.night, [FAILED])
    platform.incidents.end_build(platform.night)
    with pytest.raises(DatasetError, match="while critical incidents are open: #1 "):
        platform.require_sound_data()
    (platform.settings.data_dir / "incidents.db").unlink()
    with pytest.raises(DatasetError, match="was not built to its end: run `axd night` again"):
        platform.require_sound_data()


@pytest.mark.parametrize("what_is_left", [b"no database at all" * 100, b"SQLite format 3\0" * 50])
def test_a_damaged_book_is_named(book: Incidents, tmp_path: Path, what_is_left: bytes) -> None:
    book.record(MONDAY, [FAILED])
    file = tmp_path / "data" / "incidents.db"
    file.write_bytes(what_is_left)
    with pytest.raises(QualityError, match=r"incidents\.db cannot be used: file is not a database"):
        book.open()


def test_asking_for_a_wrong_night_is_no_trouble_with_the_data(chain: Chain) -> None:
    chain.land()
    night = chain.platform.night
    for wrong in (night - timedelta(days=1), night + timedelta(days=1)):
        with pytest.raises(LandingError, match=f"night {wrong} cannot be landed"):
            chain.platform.land_ax(wrong)
        with pytest.raises(LandingError, match=f"night {wrong} cannot be landed"):
            chain.platform.land_carrier(wrong)
    assert chain.open_incidents() == {}


def test_a_trouble_with_the_data_blocks_and_one_with_the_model_does_not(chain: Chain) -> None:
    platform = chain.platform
    platform.incidents.begin_build()
    platform.incidents.end_build(platform.night)
    for step in (TRAIN, FORECAST):
        with pytest.raises(ValueError, match="out of luck"), platform.step(step):
            raise ValueError("out of luck")
    assert set(chain.open_incidents()) == {TRAIN.name, FORECAST.name}
    platform.require_sound_data()
    with pytest.raises(ValueError, match="out of disk"), platform.step(BUILD):
        raise ValueError("out of disk")
    with pytest.raises(DatasetError, match="#3 the warehouse is built"):
        platform.require_sound_data()
    with platform.step(BUILD):
        pass
    platform.require_sound_data()


def test_a_step_that_failed_says_so_with_its_reason(chain: Chain) -> None:
    with pytest.raises(ValueError, match="out of disk"), chain.platform.step(BUILD):
        raise ValueError("out of disk")
    incident = chain.open_incidents()[BUILD.name]
    assert (incident.message, incident.runbook) == ("ValueError: out of disk", BUILD.runbook)
    assert json.dumps(incident.sample) == "[]"
