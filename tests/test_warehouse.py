"""The warehouse beside what truly happened in the invented chain."""

from datetime import UTC, datetime

import duckdb
import pytest
from support import Chain

from axdemand.errors import WarehouseError
from axdemand.simulator import judge

# Beside the truth ------------------------------------------------------------------------------


def test_every_shipment_is_known_as_the_carrier_last_told_it(built: Chain) -> None:
    told = {
        (one.id, one.purchase_order, one.item_code, one.units, one.status, one.eta)
        for one in built.platform.carrier.shipments(datetime(2020, 1, 1, tzinfo=UTC))
    }
    known = built.rows(
        "select shipment_id, purchase_order, item_id, units, status, eta"
        " from stg_carrier__shipments"
    )
    assert len(known) == len(told) > 20
    assert set(known) == told


def test_every_unit_is_sold_on_the_day_it_was_bought(built: Chain) -> None:
    ((units, different),) = built.rows(judge.SALES)
    assert units > 1000
    assert different == 0


def test_reading_while_the_warehouse_is_built_is_an_error_and_not_a_crash(chain: Chain) -> None:
    with (
        duckdb.connect(str(chain.platform.warehouse.database)),
        pytest.raises(WarehouseError, match="the warehouse cannot be read now"),
        chain.platform.warehouse.read(),
    ):
        pytest.fail("somebody writes to it")


def test_reading_a_warehouse_that_is_not_there_says_what_to_do(chain: Chain) -> None:
    with (
        pytest.raises(WarehouseError, match="build it first"),
        chain.platform.warehouse.read(),
    ):
        pytest.fail("there is nothing to read")
