"""The carrier's shipments API: what is on its way to the warehouse, and when it will arrive.

AX keeps the date the supplier promised. The carrier knows about delays, so the expected arrival
comes from here.
"""

import logging
import random
import time
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from typing import Annotated

import httpx
import pyarrow as pa
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from axdemand.errors import SourceError

log = logging.getLogger(__name__)

ATTEMPTS = 4
TIMEOUT_S = 20.0  # for one wait on the network
LONGEST_PAUSE_S = 30.0
RETRIED_STATUSES = {429, 500, 502, 503, 504}
# For all pages together. Every single wait can be short, and the whole have no end.
LONGEST_TALK_S = 900.0
MOST_MB = 200
MOST_PAGES = 10_000
# Moments outside are no moments, and some cannot be told in UTC.
EARLIEST, LATEST = datetime(2000, 1, 1, tzinfo=UTC), datetime(2100, 1, 1, tzinfo=UTC)

SHIPMENT_SCHEMA = pa.schema(
    [
        ("shipment_id", pa.string()),
        ("purchase_order", pa.string()),
        ("item_code", pa.string()),
        ("units", pa.int64()),
        ("status", pa.string()),
        ("eta", pa.date32()),
        ("updated_at", pa.timestamp("us")),
    ]
)


class Shipment(BaseModel):
    """One shipment as the carrier last knew it."""

    model_config = ConfigDict(extra="ignore", frozen=True, strict=True)

    id: Annotated[str, Field(min_length=1)]
    purchase_order: Annotated[str, Field(min_length=1)]
    item_code: Annotated[str, Field(min_length=1)]
    # Nothing is left of a shipment that was called off.
    units: Annotated[int, Field(ge=0, le=1_000_000)]
    # The carrier's word for it. No number depends on it, so a new word stops nothing.
    status: Annotated[str, Field(min_length=1)]
    # None while the carrier does not know.
    eta: date | None
    updated_at: Annotated[AwareDatetime, Field(ge=EARLIEST, lt=LATEST)]


class _Page(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)

    shipments: list[Shipment]
    # Where the next page starts; none, or an empty one, after the last page. It is sent back as a
    # part of an address, which cannot have any length.
    next_cursor: Annotated[str, Field(max_length=2000)] | None


class CarrierClient:
    """Asks the API page by page, and again after a pause when it is overloaded or unreachable."""

    def __init__(
        self,
        base_url: str,
        transport: httpx.BaseTransport | None = None,
        pause: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._base_url = base_url
        self._transport = transport
        self._pause = pause
        self._clock = clock

    def shipments(self, updated_since: datetime) -> list[Shipment]:
        """Every shipment that is new or changed since that moment, once each.

        One that changes while the pages are read comes again on a later page. The later one counts.
        """
        since = updated_since.astimezone(UTC).isoformat()
        with httpx.Client(
            base_url=self._base_url, timeout=TIMEOUT_S, transport=self._transport
        ) as client:
            found = {
                shipment.id: shipment
                for page in self._pages(client, since)
                for shipment in page.shipments
            }
        return list(found.values())

    def _pages(self, client: httpx.Client, since: str) -> Iterator[_Page]:
        query = {"updated_since": since}
        limits = _Limits(self._clock)
        given: set[str] = set()
        for _ in range(MOST_PAGES):
            try:
                page = _Page.model_validate_json(self._get(client, query, limits))
            except ValidationError as error:
                told = _first_mistake(error)
                raise SourceError(f"the carrier's answer is not as agreed: {told}") from error
            yield page
            cursor = page.next_cursor
            if not cursor:
                return
            if cursor in given:
                raise SourceError(
                    f"the carrier's API leads back to a page it has given: {cursor!r:.80}"
                )
            given.add(cursor)
            query = {"updated_since": since, "cursor": cursor}
        raise SourceError(f"the carrier's API gave more than {MOST_PAGES} pages")

    def _get(self, client: httpx.Client, query: dict[str, str], limits: "_Limits") -> bytes:
        attempt = 1
        while True:
            try:
                return _ask(client, query, limits)
            except _Busy as busy:
                if attempt == ATTEMPTS:
                    raise SourceError(f"the carrier's API did not answer: {busy}") from busy
                log.warning("carrier: %s, attempt %d of %d", busy, attempt, ATTEMPTS)
                usual_s = 2**attempt * random.uniform(0.5, 1)  # noqa: S311
                self._pause(min(busy.wait_s or usual_s, LONGEST_PAUSE_S))
                attempt += 1


class _Busy(Exception):
    """No answer this time, and there may be one later: after so many seconds, if it says so."""

    def __init__(self, reason: str, wait_s: float | None = None) -> None:
        super().__init__(reason)
        self.wait_s = wait_s


class _Limits:
    """How long all answers of one listing may take, and how large they may be."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._end = clock() + LONGEST_TALK_S
        self._bytes_left = MOST_MB * 2**20

    def read(self, response: httpx.Response) -> bytes:
        content = bytearray()
        for part in response.iter_bytes():
            content += part
            self._bytes_left -= len(part)
            if self._bytes_left < 0:
                raise SourceError(f"the carrier's API gave more than {MOST_MB} MB")
            if self._clock() > self._end:
                minutes = f"{LONGEST_TALK_S / 60:.0f} minutes"
                raise SourceError(f"the carrier's API was not done after {minutes}")
        return bytes(content)


def _ask(client: httpx.Client, query: dict[str, str], limits: _Limits) -> bytes:
    try:
        with client.stream("GET", "/v1/shipments", params=query) as response:
            if response.status_code in RETRIED_STATUSES:
                wait_s = _seconds(response.headers.get("retry-after"))
                raise _Busy(f"HTTP {response.status_code}", wait_s)
            if response.status_code != httpx.codes.OK:
                raise SourceError(
                    f"the carrier's API refuses to answer: HTTP {response.status_code}"
                )
            return limits.read(response)
    except httpx.RequestError as error:
        raise _Busy(f"{type(error).__name__}: {error}") from error


def _seconds(header: str | None) -> float | None:
    """A Retry-After given in seconds. A date is ignored: the usual pause is taken instead."""
    return float(header) if header is not None and header.isdecimal() else None


def _first_mistake(error: ValidationError) -> str:
    """One mistake with its place, because people read it. A page can have thousands."""
    first = error.errors(include_url=False)[0]
    place = ".".join(str(part) for part in first["loc"]) or "the page"
    more = f" and {error.error_count() - 1} more" if error.error_count() > 1 else ""
    return f"{place}: {first['msg']}, not {first['input']!r:.80}{more}"


def shipment_table(shipments: list[Shipment]) -> pa.Table:
    """The shipments as the rows that are landed; moments in UTC without a zone, as AX has them."""
    return pa.Table.from_pylist(
        [
            {
                "shipment_id": one.id,
                "purchase_order": one.purchase_order,
                "item_code": one.item_code,
                "units": one.units,
                "status": one.status,
                "eta": one.eta,
                "updated_at": one.updated_at.astimezone(UTC).replace(tzinfo=None),
            }
            for one in shipments
        ],
        schema=SHIPMENT_SCHEMA,
    )
