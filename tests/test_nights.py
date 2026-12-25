"""The calendar: what the landing at five in the morning is the first to see."""

import re
from datetime import UTC, date, datetime, timedelta

import yaml
from hypothesis import given
from hypothesis import strategies as st
from support import project_file

from axdemand.nights import (
    KYIV,
    days,
    first_night_after,
    is_week_start,
    landing_moment,
    tonight,
)

FROM = datetime(2020, 1, 1, tzinfo=UTC)
moments = st.integers(min_value=0, max_value=10 * 365 * 24 * 60).map(
    lambda minutes: FROM + timedelta(minutes=minutes)
)


def test_a_landing_belongs_to_the_last_five_oclock_that_has_passed() -> None:
    assert tonight(datetime(2026, 3, 2, 5, 0, tzinfo=KYIV)) == date(2026, 3, 2)
    assert tonight(datetime(2026, 3, 2, 4, 59, tzinfo=KYIV)) == date(2026, 3, 1)


def test_python_and_sql_agree_on_when_a_change_is_seen_first() -> None:
    """dbt holds the macro against these examples in every build, and this is the other side."""
    file = project_file("warehouse", "models", "staging", "_unit_tests.yml")
    unit_tests = {test["name"]: test for test in yaml.safe_load(file.read_text())["unit_tests"]}
    example = unit_tests["a_receipt_is_known_from_the_next_landing_at_five"]
    receipts = example["given"][1]["rows"]
    moments_by_id = re.findall(r"select (\d+)(?: as RECID)?, timestamp '([^']+)'", receipts)
    expected = {row["till_line_id"]: row["known_from"] for row in example["expect"]["rows"]}
    assert len(moments_by_id) == len(expected) == 8
    for number, moment in moments_by_id:
        committed = datetime.fromisoformat(moment).replace(tzinfo=UTC)
        assert first_night_after(committed) == expected[int(number)], moment


@given(moments)
def test_the_first_landing_after_a_change_is_the_only_one_that_can_be_first(
    committed: datetime,
) -> None:
    night = first_night_after(committed)
    assert landing_moment(night) > committed, "the landing must come after the change"
    assert landing_moment(night - timedelta(days=1)) <= committed, "an earlier one saw it already"


def test_days_leave_out_the_end() -> None:
    assert list(days(date(2026, 2, 27), date(2026, 3, 2))) == [
        date(2026, 2, 27),
        date(2026, 2, 28),
        date(2026, 3, 1),
    ]


def test_weeks_start_on_monday() -> None:
    assert is_week_start(date(2026, 3, 2))
    assert not is_week_start(date(2026, 3, 1))
