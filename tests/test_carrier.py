"""The carrier's API: pages, bad days, and answers that are not as agreed."""

import errno
import json
import socket
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from typing import Any

import httpx
import pytest
from support import Chain

from axdemand.errors import SourceError
from axdemand.lake import Manifest
from axdemand.landing import CARRIER_OVERLAP, CARRIER_STARTS, land_carrier
from axdemand.simulator.carrier_api import CarrierStandIn
from axdemand.simulator.faults import begin_next_night
from axdemand.simulator.world import SimulatedClock, World
from axdemand.sources.carrier import (
    ATTEMPTS,
    TIMEOUT_S,
    CarrierClient,
    Shipment,
    shipment_table,
)

LONG_AGO = datetime(2020, 1, 1, tzinfo=UTC)


def shipment(number: int, eta: str = "2026-03-10", updated_at: str = "2026-03-01T10:00:00+00:00"):  # type: ignore[no-untyped-def]
    return {
        "id": f"SHP-{number}",
        "purchase_order": f"PO-{number}",
        "item_code": "TVS-00001",
        "units": 5,
        "status": "booked",
        "eta": eta,
        "updated_at": updated_at,
    }


def page(*shipments: dict[str, object], next_cursor: str | None = None) -> httpx.Response:
    return httpx.Response(200, json={"shipments": shipments, "next_cursor": next_cursor})


class Bytes(httpx.SyncByteStream):
    """What comes over the wire, not unpacked before it is read."""

    def __init__(self, content: bytes) -> None:
        self._content = content

    def __iter__(self) -> Iterator[bytes]:
        yield self._content


class Carrier:
    """Gives the answers it was told to give, in order, and remembers what it was asked."""

    def __init__(self, *answers: httpx.Response | Exception) -> None:
        self._answers: Iterator[httpx.Response | Exception] = iter(answers)
        self.asked: list[dict[str, str]] = []
        self.waits: list[dict[str, float]] = []
        self.pauses: list[float] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(dict(request.url.params))
        self.waits.append(request.extensions["timeout"])
        answer = next(self._answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def client(self, clock: Callable[[], float] = time.monotonic) -> CarrierClient:
        transport = httpx.MockTransport(self)
        return CarrierClient("http://carrier.invalid", transport, self.pauses.append, clock)


def test_every_page_is_read() -> None:
    carrier = Carrier(page(shipment(1), shipment(2), next_cursor="two"), page(shipment(3)))
    found = carrier.client().shipments(LONG_AGO)
    assert [one.id for one in found] == ["SHP-1", "SHP-2", "SHP-3"]
    assert carrier.asked[1] == {"updated_since": "2020-01-01T00:00:00+00:00", "cursor": "two"}


def test_an_answer_that_comes_in_pieces_is_read_whole() -> None:
    whole = page(shipment(1), shipment(2)).content
    pieces = [whole[start : start + 100] for start in range(0, len(whole), 100)]
    found = Carrier(httpx.Response(200, content=iter(pieces))).client().shipments(LONG_AGO)
    assert [one.id for one in found] == ["SHP-1", "SHP-2"]


def test_a_shipment_that_changes_between_the_pages_is_there_once_as_it_is_now() -> None:
    carrier = Carrier(
        page(shipment(1, eta="2026-03-10"), next_cursor="next"),
        page(shipment(2), shipment(1, eta="2026-03-17", updated_at="2026-03-01T11:00:00+00:00")),
    )
    found = {one.id: one.eta for one in carrier.client().shipments(LONG_AGO)}
    assert found == {"SHP-1": date(2026, 3, 17), "SHP-2": date(2026, 3, 10)}


@pytest.mark.parametrize(
    "trouble", [httpx.Response(503), httpx.Response(429), httpx.ConnectError("refused")]
)
def test_a_passing_trouble_is_waited_out(trouble: httpx.Response | Exception) -> None:
    carrier = Carrier(trouble, trouble, page(shipment(1)))
    assert len(carrier.client().shipments(LONG_AGO)) == 1
    assert len(carrier.pauses) == 2
    assert 0 < carrier.pauses[0] <= 2 < carrier.pauses[1] * 2, "the second pause is longer"


@pytest.mark.parametrize(("chosen", "pauses"), [(min, [1, 2, 4]), (max, [2, 4, 8])])
def test_every_pause_is_twice_as_long_as_the_one_before(
    chosen: Callable[[float, float], float], pauses: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Give or take: clients that failed together must not all come back together."""
    monkeypatch.setattr("random.uniform", chosen)
    carrier = Carrier(*[httpx.Response(503)] * (ATTEMPTS - 1), page(shipment(1)))
    carrier.client().shipments(LONG_AGO)
    assert carrier.pauses == pauses


def test_the_pause_is_as_long_as_the_carrier_asks_for_but_not_for_ever() -> None:
    carrier = Carrier(
        httpx.Response(429, headers={"Retry-After": "7"}),
        httpx.Response(429, headers={"Retry-After": "3600"}),
        httpx.Response(429, headers=[(b"Retry-After", "²".encode("latin-1"))]),
        page(shipment(1)),
    )
    carrier.client().shipments(LONG_AGO)
    assert carrier.pauses[:2] == [7, 30]
    assert carrier.pauses[2] <= 8, "what is no number of seconds is ignored"


def test_a_carrier_that_stays_down_is_an_error_that_says_why() -> None:
    carrier = Carrier(*[httpx.Response(503)] * ATTEMPTS)
    with pytest.raises(SourceError, match="did not answer: HTTP 503"):
        carrier.client().shipments(LONG_AGO)
    assert (len(carrier.asked), len(carrier.pauses)) == (ATTEMPTS, ATTEMPTS - 1)


def test_no_wait_is_longer_than_agreed() -> None:
    carrier = Carrier(page())
    carrier.client().shipments(LONG_AGO)
    assert set(carrier.waits[0].values()) == {TIMEOUT_S}


def test_a_carrier_that_takes_the_call_and_says_nothing_is_given_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("axdemand.sources.carrier.TIMEOUT_S", 0.05)
    pauses: list[float] = []
    with socket.create_server(("127.0.0.1", 0), backlog=ATTEMPTS) as silent:
        client = CarrierClient(f"http://127.0.0.1:{silent.getsockname()[1]}", pause=pauses.append)
        with pytest.raises(SourceError, match="did not answer: ReadTimeout: timed out"):
            client.shipments(LONG_AGO)
    assert len(pauses) == ATTEMPTS - 1


def test_an_answer_that_comes_drop_by_drop_is_not_waited_for_without_end() -> None:
    """No single wait is long, so the time for one says nothing about the whole."""
    now = 0.0

    def drops() -> Iterator[bytes]:
        nonlocal now
        for _ in range(1000):
            now += TIMEOUT_S - 1
            yield b" "

    carrier = Carrier(page(shipment(1), next_cursor="two"), httpx.Response(200, content=drops()))
    with pytest.raises(SourceError, match="was not done after 15 minutes"):
        carrier.client(clock=lambda: now).shipments(LONG_AGO)
    assert len(carrier.asked) == 2


def test_an_answer_that_is_far_too_large_is_not_read_to_its_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("axdemand.sources.carrier.MOST_MB", 3)
    given = iter(range(1, 100))
    megabytes = (b" " * 2**20 for _ in given)
    with pytest.raises(SourceError, match="gave more than 3 MB"):
        Carrier(httpx.Response(200, content=megabytes)).client().shipments(LONG_AGO)
    assert next(given) == 5


def test_pages_that_lead_back_to_one_another_are_noticed() -> None:
    carrier = Carrier(
        page(shipment(1), next_cursor="two"),
        page(shipment(2), next_cursor="three"),
        page(shipment(1), next_cursor="two"),
    )
    with pytest.raises(SourceError, match="leads back to a page it has given: 'two'"):
        carrier.client().shipments(LONG_AGO)


def test_an_empty_cursor_is_the_end() -> None:
    carrier = Carrier(page(shipment(1), next_cursor=""))
    assert len(carrier.client().shipments(LONG_AGO)) == 1


def test_an_answer_that_cannot_be_unpacked_is_asked_for_again() -> None:
    broken = httpx.Response(200, headers={"content-encoding": "gzip"}, stream=Bytes(b"no gzip"))
    carrier = Carrier(broken, page(shipment(1)))
    assert len(carrier.client().shipments(LONG_AGO)) == 1


def test_a_refusal_is_not_asked_again() -> None:
    carrier = Carrier(httpx.Response(401))
    with pytest.raises(SourceError, match="refuses to answer: HTTP 401"):
        carrier.client().shipments(LONG_AGO)
    assert carrier.pauses == []


@pytest.mark.parametrize(
    "broken",
    [
        {"units": -1},
        {"units": 10**30},  # no column holds it
        {"units": "5"},
        {"eta": "soon"},
        {"updated_at": "2026-03-01T10:00:00"},  # without a time zone it could be any hour
        {"updated_at": "0001-01-01T00:00:00+02:00"},  # in UTC there is no such year
        {"id": ""},
    ],
)
def test_an_answer_that_is_not_as_agreed_is_refused(broken: dict[str, object]) -> None:
    carrier = Carrier(page({**shipment(1), **broken}))
    with pytest.raises(SourceError, match="not as agreed"):
        carrier.client().shipments(LONG_AGO)


def test_a_cursor_too_long_for_an_address_is_refused() -> None:
    with pytest.raises(SourceError, match="next_cursor: String should have at most 2000 char"):
        Carrier(page(next_cursor="c" * 2001)).client().shipments(LONG_AGO)


@pytest.mark.parametrize(
    ("mistakes", "others"), [(1, ""), (2, " and 1 more"), (1000, " and 999 more")]
)
def test_of_many_mistakes_the_first_is_told(mistakes: int, others: str) -> None:
    """The message goes to the incident book, and people read it."""
    wrong = [{**shipment(number), "units": "five " * 100} for number in range(mistakes)]
    with pytest.raises(SourceError) as refused:
        Carrier(page(*wrong)).client().shipments(LONG_AGO)
    start = "'" + "five " * 15 + "five"  # 80 characters of it
    assert str(refused.value).endswith(
        f": shipments.0.units: Input should be a valid integer, not {start}{others}"
    )


def test_a_shipment_that_is_only_unusual_is_taken() -> None:
    """One was called off, one has no date yet, and one is in a state nobody has heard of."""
    carrier = Carrier(
        page({**shipment(1), "units": 0}, {**shipment(2), "eta": None}),
        page({**shipment(3), "status": "at customs"}),
    )
    landed = shipment_table(
        carrier.client().shipments(LONG_AGO) + carrier.client().shipments(LONG_AGO)
    )
    assert landed.select(["units", "eta", "status"]).to_pylist() == [
        {"units": 0, "eta": date(2026, 3, 10), "status": "booked"},
        {"units": 5, "eta": None, "status": "booked"},
        {"units": 5, "eta": date(2026, 3, 10), "status": "at customs"},
    ]


def test_an_answer_that_is_no_json_is_refused() -> None:
    carrier = Carrier(httpx.Response(200, text="<html>Service page</html>"))
    with pytest.raises(SourceError, match="not as agreed: the page: Invalid JSON"):
        carrier.client().shipments(LONG_AGO)


def test_a_shipment_is_landed_as_the_carrier_tells_it() -> None:
    said = shipment(1, eta="2026-03-10", updated_at="2026-03-01T12:00:00+02:00")
    assert shipment_table([Shipment.model_validate_json(json.dumps(said))]).to_pylist() == [
        {
            "shipment_id": "SHP-1",
            "purchase_order": "PO-1",
            "item_code": "TVS-00001",
            "units": 5,
            "status": "booked",
            "eta": date(2026, 3, 10),
            "updated_at": datetime(2026, 3, 1, 10),  # noqa: DTZ001  # UTC, as every landed moment
        }
    ]


def test_a_night_without_news_has_the_same_columns() -> None:
    (one,) = Carrier(page(shipment(1))).client().shipments(LONG_AGO)
    assert shipment_table([]).schema == shipment_table([one]).schema


def land(chain: Chain, carrier: Carrier) -> Manifest:
    platform = chain.platform
    return land_carrier(carrier.client(), platform.lake, platform.night, platform.clock)


def test_a_night_that_is_landed_is_not_asked_for_again(chain: Chain) -> None:
    carrier = Carrier(page(shipment(1)))
    assert land(chain, carrier) == land(chain, carrier)
    assert len(carrier.asked) == 1


def test_a_night_asks_for_what_has_changed_since_the_last_one(chain: Chain) -> None:
    """And for a little more: the carrier's clock need not agree with ours."""
    carrier = Carrier(page(shipment(1), shipment(2)), page(shipment(2, eta="2026-03-17")))
    first = land(chain, carrier)
    begin_next_night(chain.platform.world)
    second = land(chain, carrier)
    asked = [datetime.fromisoformat(query["updated_since"]) for query in carrier.asked]
    assert asked == [CARRIER_STARTS, first.read_at - CARRIER_OVERLAP]
    landed = [(night.source, night.tables["shipments"]) for night in (first, second)]
    assert [(source, table.mode, table.rows) for source, table in landed] == [
        ("carrier", "full", 2),
        ("carrier", "changes", 1),
    ]


@pytest.fixture
def over_http(tiny_world: World) -> Iterator[Callable[[], CarrierClient]]:
    """The invented carrier behind a real socket."""
    server = CarrierStandIn(tiny_world, SimulatedClock(tiny_world)).server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield lambda: CarrierClient(f"http://127.0.0.1:{server.server_address[1]}")
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def test_the_invented_carrier_says_the_same_over_http(
    tiny_world: World, over_http: Callable[[], CarrierClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("axdemand.simulator.carrier_api.PAGE_SIZE", 7)
    stand_in = CarrierStandIn(tiny_world, SimulatedClock(tiny_world))
    inside = CarrierClient("http://carrier.invalid", stand_in.transport())
    found = over_http().shipments(LONG_AGO)
    assert found == inside.shipments(LONG_AGO)
    assert len(found) > 14, "needs three pages to say anything about paging"
    assert len({one.id for one in found}) == len(found)


def test_the_invented_carrier_refuses_a_query_it_does_not_understand(tiny_world: World) -> None:
    stand_in = CarrierStandIn(tiny_world, SimulatedClock(tiny_world))
    assert stand_in.answer({"updated_since": "yesterday"})[0] == 400
    assert stand_in.answer({})[0] == 400
    assert stand_in.answer({"updated_since": "2026-01-01T00:00:00+00:00", "cursor": "x"})[0] == 400


def test_a_night_without_the_carrier_goes_on_and_the_next_one_catches_up(chain: Chain) -> None:
    undisturbed = chain.copy_to(chain.platform.settings.data_dir.with_name("undisturbed"))
    chain.land()
    chain.next_night("carrier-down")
    incident = chain.open_incidents()["the carrier's shipments are landed"]
    assert not incident.is_critical, "yesterday's shipments will do"
    assert "HTTP 503" in incident.message
    chain.next_night()
    assert chain.open_incidents() == {}
    undisturbed.land()
    undisturbed.next_night()
    undisturbed.next_night()
    assert _known(chain) == _known(undisturbed)


def _known(chain: Chain) -> dict[str, str]:
    import pyarrow.parquet as pq

    lake = chain.platform.lake
    known = {}
    for night in lake.nights("carrier"):
        for row in pq.read_table(lake.folder("carrier", night) / "shipments.parquet").to_pylist():
            known[row["shipment_id"]] = json.dumps(
                [row["status"], row["eta"].isoformat(), row["updated_at"].isoformat()]
            )
    return known


def test_shipments_that_cannot_be_landed_for_another_reason_stop_the_night(
    chain: Chain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a silent carrier may be ignored. A full disk is our own trouble."""

    def full(*_: Any) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    chain.land()
    monkeypatch.setattr("axdemand.platform.land_carrier", full)
    with pytest.raises(OSError, match="No space left"):
        chain.platform.land_carrier(chain.platform.night)
    assert chain.open_incidents()["the carrier's shipments are landed"].is_critical


def test_the_first_night_needs_the_carrier(chain: Chain) -> None:
    world = chain.platform.world
    world.save_state(world.state().model_copy(update={"carrier_is_down": True}))
    with pytest.raises(SourceError):
        chain.platform.land_carrier(chain.platform.night)
    assert chain.open_incidents()["the carrier's shipments are landed"].is_critical
