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
TIMEOUT_S = 20.0
LONGEST_WAIT_S = 30.0
RETRIED_STATUSES = {429, 500, 502, 503, 504}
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
    # Where the next page starts; none after the last one.
    next_cursor: str | None


class CarrierClient:
    """Asks the API page by page, and again after a pause when it is overloaded or unreachable."""

    def __init__(
        self,
        base_url: str,
        transport: httpx.BaseTransport | None = None,
        pause: Callable[[float], None] = time.sleep,
    ) -> None:
        self._base_url = base_url
        self._transport = transport
        self._pause = pause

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
        for _ in range(MOST_PAGES):
            try:
                page = _Page.model_validate_json(self._get(client, query))
            except ValidationError as error:
                raise SourceError(f"the carrier's answer is not as agreed: {error}") from error
            yield page
            if page.next_cursor is None:
                return
            query = {"updated_since": since, "cursor": page.next_cursor}
        raise SourceError(f"the carrier's API gave more than {MOST_PAGES} pages")

    def _get(self, client: httpx.Client, query: dict[str, str]) -> bytes:
        attempt = 1
        while True:
            try:
                return _ask(client, query)
            except _Busy as busy:
                if attempt == ATTEMPTS:
                    raise SourceError(f"the carrier's API did not answer: {busy}") from busy
                log.warning("carrier: %s, attempt %d of %d", busy, attempt, ATTEMPTS)
                usual_s = 2**attempt * random.uniform(0.5, 1)  # noqa: S311
                self._pause(min(busy.wait_s or usual_s, LONGEST_WAIT_S))
                attempt += 1


class _Busy(Exception):
    """No answer this time, and there may be one later: after so many seconds, if it says so."""

    def __init__(self, reason: str, wait_s: float | None = None) -> None:
        super().__init__(reason)
        self.wait_s = wait_s


def _ask(client: httpx.Client, query: dict[str, str]) -> bytes:
    try:
        response = client.get("/v1/shipments", params=query)
    except httpx.TransportError as error:
        raise _Busy(f"{type(error).__name__}: {error}") from error
    if response.status_code in RETRIED_STATUSES:
        wait_s = _seconds(response.headers.get("retry-after"))
        raise _Busy(f"HTTP {response.status_code}", wait_s)
    if response.status_code != httpx.codes.OK:
        raise SourceError(f"the carrier's API refuses to answer: HTTP {response.status_code}")
    return response.content


def _seconds(header: str | None) -> float | None:
    """A Retry-After given in seconds. A date is ignored: the usual pause is taken instead."""
    return float(header) if header is not None and header.isdigit() else None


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
