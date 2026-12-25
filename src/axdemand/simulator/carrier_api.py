"""The invented carrier's API: the answers `CarrierClient` gets when there is no real carrier.

`answer` is a plain function from a query to a response body, so the same answers can be given in
process (`transport`) or by a small HTTP server (`server`).
"""

import json
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import httpx

from axdemand.errors import SimulationError
from axdemand.nights import Clock
from axdemand.simulator.world import World

PAGE_SIZE = 200
PATH = "/v1/shipments"
EPOCH = "1970-01-01T00:00:00"

Answer = tuple[int, dict[str, object]]
NO_SUCH_PATH: Answer = (404, {"error": "no such path"})

# Each shipment as of now, if it changed since the moment asked for.
CHANGED_SHIPMENTS = """
    select shipment_id, purchase_id, item_code, units, status, eta, moment
    from (
        select *, row_number() over (partition by shipment_id order by moment desc) as updates_after
        from shipment
        where moment < $now
    )
    where updates_after = 1 and moment >= $since and (moment, shipment_id) > ($after, $after_id)
    order by moment, shipment_id
    limit $page_size + 1
"""


class CarrierStandIn:
    """What the carrier would answer at the chain's present moment."""

    def __init__(self, world: World, clock: Clock) -> None:
        self._world = world
        self._clock = clock

    def answer(self, query: dict[str, str]) -> Answer:
        """The HTTP status and the body for `GET /v1/shipments`."""
        if self._world.state().carrier_is_down:
            return 503, {"error": "down for maintenance"}
        try:
            since = datetime.fromisoformat(query["updated_since"]).astimezone(UTC)
            after, _, after_id = query.get("cursor", f"{EPOCH}|").partition("|")
            after_moment = datetime.fromisoformat(after)
        except (KeyError, ValueError):
            return 400, {"error": "updated_since must be a moment, and cursor one that was given"}
        with self._world.open_journal() as connection:
            rows = connection.execute(
                CHANGED_SHIPMENTS,
                {
                    "now": self._clock.now().astimezone(UTC).replace(tzinfo=None),
                    "since": since.replace(tzinfo=None),
                    "page_size": PAGE_SIZE,
                    "after": after_moment,
                    "after_id": after_id,
                },
            ).fetchall()
        shipments = [
            {
                "id": shipment_id,
                "purchase_order": purchase_id,
                "item_code": item_code,
                "units": units,
                "status": status,
                "eta": eta.isoformat(),
                "updated_at": moment.replace(tzinfo=UTC).isoformat(),
            }
            for shipment_id, purchase_id, item_code, units, status, eta, moment in rows[:PAGE_SIZE]
        ]
        last = rows[PAGE_SIZE - 1] if len(rows) > PAGE_SIZE else None
        # The place in the order, not a page number: rows that move meanwhile shift nobody else.
        next_cursor = None if last is None else f"{last[-1].isoformat()}|{last[0]}"
        return 200, {"shipments": shipments, "next_cursor": next_cursor}

    def transport(self) -> httpx.MockTransport:
        """The carrier inside this process, for httpx."""

        def handle(request: httpx.Request) -> httpx.Response:
            is_known = request.url.path == PATH
            status, body = self.answer(dict(request.url.params)) if is_known else NO_SUCH_PATH
            return httpx.Response(status, json=body)

        return httpx.MockTransport(handle)

    def server(self, host: str, port: int) -> ThreadingHTTPServer:
        """The carrier as an HTTP server, not started yet."""
        answer = self.answer

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                parts = urlsplit(self.path)
                query = {name: values[-1] for name, values in parse_qs(parts.query).items()}
                status, body = answer(query) if parts.path == PATH else NO_SUCH_PATH
                content = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)

            def log_message(self, format: str, *args: object) -> None:
                """Nothing: the client logs what matters."""

        try:
            return ThreadingHTTPServer((host, port), Handler)
        except OSError as error:
            raise SimulationError(f"cannot listen on {host}:{port}: {error}") from error
