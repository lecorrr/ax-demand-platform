"""Each trouble the invented chain can have, and what the platform makes of it.

That they are noticed, by whom, that nothing is published meanwhile, and that harmless ones do not
raise an alarm.
"""

import re
from datetime import date, timedelta

import pytest
from support import Chain

from axdemand.errors import DatasetError, SimulationError
from axdemand.explain import explain_day
from axdemand.simulator.faults import FAULTS, begin_next_night

# An ordinary Thursday with nothing else going on.
DAY = date(2026, 3, 5)


@pytest.fixture
def ordinary(chain: Chain) -> Chain:
    chain.land_until(date(2026, 3, 4))
    return chain


def test_a_balance_that_drifts_blocks_until_it_is_repaired(ordinary: Chain) -> None:
    ordinary.next_night("balance-drift")
    (finding,) = ordinary.build()
    assert (finding.check, finding.is_critical) == ("restored_stock_matches_ax", True)
    (row,) = finding.sample
    assert int(row["ax_units"]) - int(row["restored_units"]) == 3
    with pytest.raises(DatasetError, match="restored_stock_matches_ax"):
        ordinary.platform.require_sound_data()
    ordinary.next_night()
    ordinary.next_night()
    ordinary.build()
    assert "restored_stock_matches_ax" not in ordinary.open_incidents()
    ordinary.platform.require_sound_data()


def test_a_statement_posted_twice_is_found_in_sales_and_in_stock(ordinary: Chain) -> None:
    ordinary.next_night("double-posting")
    findings = {finding.check: finding for finding in ordinary.build()}
    assert set(findings) == {"till_sales_match_the_ledger", "restored_stock_matches_ax"}
    for row in findings["till_sales_match_the_ledger"].sample:
        assert int(row["ledger_units"]) == 2 * int(row["till_units"])
    # A row of the sample leads to the document.
    row = findings["restored_stock_matches_ax"].sample[0]
    day = ordinary.platform.night - timedelta(days=1)
    said = "\n".join(
        explain_day(ordinary.platform.warehouse, row["location_id"], row["item_id"], day)
    )
    sold = re.search(
        r"-(\d+) till sale ST-\S+, known since 2026-03-05; -(\d+) in AX's ledger", said
    )
    assert sold is not None
    assert int(sold[2]) == 2 * int(sold[1])
    assert f"{row['restored_units']} last night, against {row['ax_units']} in AX" in said
    ordinary.next_night()
    ordinary.next_night()
    ordinary.build()
    assert not set(findings) & set(ordinary.open_incidents()), "the reversal ends both"


def test_a_kind_of_movement_nobody_has_explained_blocks(ordinary: Chain) -> None:
    ordinary.next_night("unknown-code")
    (finding,) = ordinary.build()
    assert (finding.check, finding.runbook) == ("ledger_codes_are_known", "unknown-code")
    assert finding.sample[0]["movement_code"] == "2"
    with pytest.raises(DatasetError, match="ledger_codes_are_known"):
        ordinary.platform.require_sound_data()


@pytest.mark.parametrize("fault", ["unknown-code", "double-posting", "balance-drift"])
def test_after_a_failed_check_every_table_is_still_of_last_night(
    ordinary: Chain, fault: str
) -> None:
    """Were some of the night before, nobody could look at what is wrong, or trust the rest."""
    ordinary.next_night(fault)
    assert any(finding.is_critical for finding in ordinary.build())
    yesterday = ordinary.platform.night - timedelta(days=1)
    days = {
        "fct_sales_daily": "business_day",
        "fct_store_day": "business_day",
        "fct_stock_movement": "stock_day",
        "fct_stock_daily": "business_day",
    }
    for table, day in days.items():
        assert ordinary.rows(f"select max({day}) from {table}") == [(yesterday,)], table
    assert ordinary.rows("select max(as_of) from demand_features") == [(date(2026, 3, 2),)]


def test_every_fault_says_what_it_did_and_an_unknown_one_is_refused(chain: Chain) -> None:
    for name in FAULTS:
        world = chain.copy_to(chain.platform.settings.data_dir.with_name(name)).platform.world
        begin_next_night(world)
        assert begin_next_night(world, name), name
    with pytest.raises(SimulationError, match="no fault 'flood': choose from balance-drift"):
        begin_next_night(chain.platform.world, "flood")
    assert chain.platform.night == date(2026, 3, 2), "a refused fault does not pass the night"
