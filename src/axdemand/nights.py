"""What a night is: the landing at 05:00 in Kyiv, and which changes it is the first to see.

AX keeps the time of a change in UTC and the business day of a document in local time. This module
is the only one in Python that converts between them; the macro `first_night_after` in the dbt
project does the same in SQL.
"""

from collections.abc import Iterator
from datetime import UTC, date, datetime, time, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

KYIV = ZoneInfo("Europe/Kyiv")
LANDING_AT = time(5)
ONE_DAY = timedelta(days=1)


class Clock(Protocol):
    """Where the time comes from: the system, or the invented chain's own calendar."""

    def now(self) -> datetime:
        """The present moment, with a time zone."""


class SystemClock:
    """The computer's clock."""

    def now(self) -> datetime:
        return datetime.now(tz=UTC)


def landing_moment(night: date) -> datetime:
    """When the landing of this night starts."""
    return datetime.combine(night, LANDING_AT, tzinfo=KYIV)


def tonight(moment: datetime) -> date:
    """The night a landing at this moment belongs to: the last 05:00 that has passed."""
    local = moment.astimezone(KYIV)
    return local.date() if local.time() >= LANDING_AT else local.date() - ONE_DAY


def first_night_after(moment: datetime) -> date:
    """The first night whose landing sees a change committed at this moment."""
    return tonight(moment) + ONE_DAY


def days(start: date, end: date) -> Iterator[date]:
    """Every date from `start` up to, not including, `end`."""
    for offset in range((end - start).days):
        yield start + timedelta(days=offset)


def is_week_start(day: date) -> bool:
    """Forecast weeks run from Monday to Sunday."""
    return day.weekday() == 0
