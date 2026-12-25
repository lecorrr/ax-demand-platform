"""Each trouble the invented chain can have, and what the platform makes of it.

docs/runbook.md tells people what to do about them. Here is that they are noticed, by whom, that
nothing is published meanwhile, and that harmless ones do not raise an alarm.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import pytest
from support import Chain

from axdemand.errors import DatasetError, SimulationError
from axdemand.explain import explain_day
from axdemand.simulator.faults import FAULTS, begin_next_night
from axdemand.simulator.replay import ReplayAx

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


def test_a_copy_of_ax_that_nobody_writes_to_any_more_publishes_nothing(
    ordinary: Chain, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It answers each night and has no news, as if a year had passed in which nobody came."""
    platform = ordinary.platform
    with monkeypatch.context() as patch:
        patch.setitem(vars(platform), "ax", ReplayAx(platform.world, Stopped(platform.clock.now())))
        ordinary.next_night()
        assert {finding.check: finding.is_critical for finding in ordinary.build()} == {
            "stores_reported_yesterday": False
        }, "all shops can be closed for a day"
        ordinary.next_night()
        findings = {finding.check: finding for finding in ordinary.build()}
        assert findings["ax_has_news"].sample == [
            {"last_reported_day": "2026-03-03", "last_business_day": "2026-03-05"}
        ]
        with pytest.raises(DatasetError, match="ax_has_news"):
            platform.require_sound_data()
    ordinary.next_night()
    assert ordinary.build() == [], "what was missed is all there, and dated as it happened"
    platform.require_sound_data()


@dataclass(frozen=True)
class Stopped:
    """A clock that shows one moment for ever."""

    moment: datetime

    def now(self) -> datetime:
        return self.moment


def test_a_statement_posted_twice_is_found_in_sales_and_in_stock(ordinary: Chain) -> None:
    ordinary.next_night("double-posting")
    findings = {finding.check: finding for finding in ordinary.build()}
    assert set(findings) == {"till_sales_match_the_ledger", "restored_stock_matches_ax"}
    for row in findings["till_sales_match_the_ledger"].sample:
        assert int(row["ledger_units"]) == 2 * int(row["till_units"])
    # The runbook sends people to `axd explain` with a row of the sample.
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


def test_an_assortment_that_is_half_written_blocks_until_it_is_whole(ordinary: Chain) -> None:
    untouched = ordinary.copy_to(ordinary.platform.settings.data_dir.with_name("untouched"))
    ordinary.next_night("half-assortment")
    (finding,) = ordinary.build()
    assert (finding.check, finding.is_critical) == ("assortment_is_whole", True)
    (row,) = finding.sample
    assert 0.5 < int(row["vanished"]) / int(row["listed_before"]) < 0.8
    ordinary.next_night()
    ordinary.build()
    assert "assortment_is_whole" not in ordinary.open_incidents()
    untouched.land_until(ordinary.platform.night)
    untouched.build()
    for table in ("fct_stock_daily", "demand_features", "dim_item"):
        query = f"select * from {table} order by all"
        assert ordinary.rows(query) == untouched.rows(query), table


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


def closing_stock(chain: Chain) -> dict[tuple[str, str, date], int]:
    query = "select location_id, item_id, business_day, closing_units from fct_stock_daily"
    return {(location, item, day): units for location, item, day, units in chain.rows(query)}


def settled_weeks(chain: Chain) -> dict[tuple[str, str, date], date]:
    query = "select location_id, item_id, week_start, settled_on from demand_targets"
    return {(location, item, week): night for location, item, week, night in chain.rows(query)}


def test_an_old_date_changes_the_stock_of_then_and_no_snapshot(ordinary: Chain) -> None:
    """The write-off belongs to January. What was known in February stays what it was."""
    ordinary.build()
    features = "select * from demand_features where as_of <= '2026-03-02' order by all"
    known_before = ordinary.rows(features)
    untouched = ordinary.copy_to(ordinary.platform.settings.data_dir.with_name("untouched"))
    untouched.next_night()
    untouched.build()
    stock_before, settled_before = closing_stock(untouched), settled_weeks(untouched)
    ordinary.next_night("late-correction")
    ordinary.build()
    assert ordinary.open_incidents() == untouched.open_incidents(), "a correction is no trouble"
    stock = closing_stock(ordinary)
    changes = {
        key: stock[key] - units for key, units in stock_before.items() if stock[key] != units
    }
    assert set(changes.values()) == {-1}
    ((location, item),) = {(location, item) for location, item, _ in changes}
    assert sorted(day for _, _, day in changes) == [
        date(2026, 1, 4) + timedelta(days=days) for days in range(60)
    ], "every day from the date of the write-off to yesterday"
    assert ordinary.rows(features) == known_before
    # A backtest that stands on an earlier night must not take these weeks for what was known then.
    settled = settled_weeks(ordinary)
    settled_anew = {key for key, night in settled.items() if night != settled_before[key]}
    weeks = [date(2025, 12, 29) + timedelta(days=7 * week) for week in range(9)]
    assert settled_anew == {(location, item, week) for week in weeks}
    assert {settled[key] for key in settled_anew} == {ordinary.platform.night}


@pytest.mark.parametrize(
    ("fault", "warnings"),
    [
        ("inventory-close", []),
        ("lost-changes", []),
        ("lost-clock", ["days_are_believable"]),
        ("archived-papers", ["posted_rows_are_still_in_ax"]),
    ],
)
def test_what_changes_no_quantity_changes_no_number(
    ordinary: Chain, fault: str, warnings: list[str]
) -> None:
    untouched = ordinary.copy_to(ordinary.platform.settings.data_dir.with_name("untouched"))
    ordinary.next_night(fault)
    untouched.next_night()
    findings = ordinary.build()
    assert [finding.check for finding in findings] == warnings
    assert not any(finding.is_critical for finding in findings)
    untouched.build()
    for table in ("fct_stock_daily", "fct_sales_daily", "demand_features", "demand_targets"):
        query = f"select * from {table} order by all"
        assert ordinary.rows(query) == untouched.rows(query), table


def test_every_fault_says_what_it_did_and_an_unknown_one_is_refused(chain: Chain) -> None:
    for name in FAULTS:
        world = chain.copy_to(chain.platform.settings.data_dir.with_name(name)).platform.world
        begin_next_night(world)
        assert begin_next_night(world, name), name
    with pytest.raises(SimulationError, match="no fault 'flood': choose from balance-drift"):
        begin_next_night(chain.platform.world, "flood")
    assert chain.platform.night == date(2026, 3, 2), "a refused fault does not pass the night"
