"""The invented chain."""

from collections.abc import Sequence
from datetime import date
from typing import Any

import numpy as np
import pytest

from axdemand.errors import SimulationError
from axdemand.simulator.chain import Size, build_chain

MONDAY = date(2026, 3, 2)
SMALL = Size(3, 18, date(2025, 9, 1), MONDAY, date(2026, 3, 30))


def test_the_same_seed_makes_the_same_chain() -> None:
    chain, again, other = (build_chain(SMALL, seed) for seed in (7, 7, 8))
    assert np.array_equal(chain.expected(100), again.expected(100))
    assert not np.array_equal(chain.expected(100), other.expected(100))


def test_customers_want_what_a_store_carries_and_nothing_else() -> None:
    chain = build_chain(SMALL, 7)
    for day in range(SMALL.day_count):
        assert np.array_equal(chain.expected(day) > 0, chain.listed(day)), chain.day(day)


@pytest.mark.parametrize(
    ("size", "message"),
    [
        ((3, 9, MONDAY, MONDAY, MONDAY), "a chain opens, then the platform goes live"),
        ((3, 9, date(2026, 1, 1), date(2026, 3, 3), date(2026, 4, 1)), "goes live on a Monday"),
        ((2, 9, date(2026, 1, 1), MONDAY, MONDAY), "needs at least 3 stores and 9 items"),
        ((3, 8, date(2026, 1, 1), MONDAY, MONDAY), "needs at least 3 stores and 9 items"),
    ],
)
def test_a_chain_that_makes_no_sense_is_refused(size: Sequence[Any], message: str) -> None:
    with pytest.raises(SimulationError, match=message):
        Size(*size)
