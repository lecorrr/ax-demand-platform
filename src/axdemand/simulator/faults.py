"""Troubles for the invented chain. Each happens in AX or at the carrier before a landing.

They change the journal, so the replay and the SQL Server stand-in show the same trouble. What the
platform should make of each one is written in docs/runbook.md and checked in tests/test_faults.py.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta

import duckdb

from axdemand.errors import SimulationError
from axdemand.simulator.ax_rows import require_fitting
from axdemand.simulator.sqlserver import AxStandIn
from axdemand.simulator.world import World

# After this many nights somebody in the back office has found and undone what was wrong.
NIGHTS_UNTIL_REPAIRED = 2
CORRECTED_DAYS_BACK = 60
ARCHIVED_AFTER_DAYS = 28
STATEMENT_ORDERS = 0  # InventTransType: a sales order, which is how a till statement is posted
COUNTING = 13
PRODUCTION = 2
# What is archived together, once it is posted and old.
ARCHIVED = {
    "RETAILTRANSACTIONSALESTRANS": "STATEMENTID <> '' and TRANSDATE < $before",
    "RETAILSTATEMENTTABLE": "year(POSTEDDATE) > 1900 and STATEMENTDATE < $before",
    "SALESLINE": "SALESSTATUS = 3 and CREATEDDATETIME < $before",
    "SALESTABLE": "SALESSTATUS = 3 and CREATEDDATETIME < $before",
    "INVENTTRANS": "(STATUSISSUE = 1 or STATUSRECEIPT = 1) and DATEPHYSICAL < $before",
}

Journal = duckdb.DuckDBPyConnection


@dataclass(frozen=True)
class Fault:
    """A trouble: what it is, and how it gets into the journal. Returns what was done."""

    about: str
    happen: Callable[[Journal, date], str]


@dataclass(frozen=True)
class Trouble:
    """A fault that has happened, and what it did."""

    fault: str
    what: str


def begin_next_night(
    world: World, fault: str | None = None, stand_in: AxStandIn | None = None
) -> str | None:
    """Let a day pass in the chain, with a fault if one is named. Returns what went wrong.

    A night begins in three places: the journal, SQL Server and the chain's own state. When a
    process is killed on the way, the next call finishes the night, with the fault it began with.
    """
    if fault is not None and fault not in FAULTS:
        raise SimulationError(f"no fault {fault!r}: choose from {', '.join(FAULTS)}")
    night = world.next_night()
    trouble = _begun(world, night)
    if trouble is None and fault is not None:
        trouble = _let_happen(world, night, fault)
    name = trouble.fault if trouble else None
    state = world.state().model_copy(
        update={
            "night": night,
            "carrier_is_down": name == "carrier-down",
            "changes_are_lost": name == "lost-changes",
        }
    )
    if stand_in is not None:
        with world.open_journal() as journal:
            stand_in.advance(journal, night, changes_are_lost=state.changes_are_lost)
    world.save_state(state)
    return trouble.what if trouble else None


def _begun(world: World, night: date) -> Trouble | None:
    """The trouble a night has begun with, when somebody was killed while beginning it."""
    with world.open_journal() as journal:
        row = journal.execute(
            "select fault, what from troubles where night = ?", [night]
        ).fetchone()
    return Trouble(*row) if row else None


def _let_happen(world: World, night: date, fault: str) -> Trouble:
    """Change the journal and write down that it was, both or neither."""
    with world.open_journal(to_change=True) as journal:
        journal.execute("begin")
        trouble = Trouble(fault, FAULTS[fault].happen(journal, night))
        require_fitting(journal, night)
        journal.execute(
            "insert into troubles values (?, ?, ?)", [night, trouble.fault, trouble.what]
        )
        journal.execute("commit")
    return trouble


def _drift_balance(journal: Journal, night: date) -> str:
    """AX's balance is off while its ledger is right. It happens when an update is cut short."""
    row = journal.execute(
        """
        select RECID, ITEMID, INVENTDIMID
        from j_INVENTSUM
        where night < $night
        qualify row_number() over (partition by RECID order by night desc) = 1
            and PHYSICALINVENT >= 5
        order by RECID
        limit 1
        """,
        {"night": night},
    ).fetchall()
    if not row:
        raise SimulationError("no balance is large enough to drift")
    number, item, dimension = row[0]
    journal.execute("create or replace temp table shift as select ? as RECID, 3 as units", [number])
    _shift_balances(journal, night)
    return f"InventSum has 3 units of {item} at {dimension} more than the ledger, for two nights"


def _shift_balances(journal: Journal, night: date) -> None:
    """Add the units in the temp table `shift` to its balances until somebody repairs them."""
    repaired = night + timedelta(days=NIGHTS_UNTIL_REPAIRED)
    for at, minute in ((night, 30), (repaired, 30)):
        # The balance as it is anyway, written again, so that there is a row to change or to repair.
        journal.execute(
            """
            insert into j_INVENTSUM by name
            select b.* replace (
                $at as night, 'U' as op, b.RECVERSION + 1 as RECVERSION,
                $at + interval 2 hour + to_minutes($minute) as moment
            )
            from j_INVENTSUM as b
            inner join shift as s on s.RECID = b.RECID
            where b.night <= $at
            qualify
                row_number() over (partition by b.RECID order by b.night desc, b.moment desc) = 1
            """,
            {"at": at, "minute": minute},
        )
    journal.execute(
        """
        update j_INVENTSUM as b
        set RECEIVED = b.RECEIVED + s.units, PHYSICALINVENT = b.PHYSICALINVENT + s.units
        from shift as s
        where s.RECID = b.RECID and b.night >= $night and b.night < $repaired
        """,
        {"night": night, "repaired": repaired},
    )


def _post_twice(journal: Journal, night: date) -> str:
    """A till statement is posted a second time, and reversed when somebody notices."""
    row = journal.execute(
        """
        select o.REFERENCEID, count(*), -sum(t.QTY)
        from j_INVENTTRANSORIGIN as o
        inner join j_INVENTTRANS as t on t.INVENTTRANSORIGIN = o.RECID and t.night = o.night
        where o.night = $night and o.REFERENCECATEGORY = $sales and o.REFERENCEID like 'SO-%'
        group by o.REFERENCEID
        order by -sum(t.QTY) desc, o.REFERENCEID
        limit 1
        """,
        {"night": night, "sales": STATEMENT_ORDERS},
    ).fetchall()
    if not row:
        raise SimulationError(
            f"no till statement is posted on {night}, so none can be posted twice"
        )
    order, lines, units = row[0]
    # The copy hangs on the same lots, as it does in AX when a posting is repeated.
    journal.execute(
        """
        create or replace temp table copied as
        select t.*
        from j_INVENTTRANS as t
        inner join j_INVENTTRANSORIGIN as o on o.RECID = t.INVENTTRANSORIGIN
        where t.night = $night and o.night = $night and o.REFERENCEID = $order
        """,
        {"night": night, "order": order},
    )
    repaired = night + timedelta(days=NIGHTS_UNTIL_REPAIRED)
    for at, sign in ((night, 1), (repaired, -1)):
        journal.execute(
            """
            insert into j_INVENTTRANS by name
            select * replace (
                $at as night, 'I' as op, $at + interval 1 hour as moment, QTY * $sign as QTY,
                (select max(RECID) from j_INVENTTRANS) + row_number() over (order by RECID)
                    as RECID,
                -- An issue is reversed by a receipt of the same rank, and a return by an issue.
                if($sign = 1, STATUSISSUE, STATUSRECEIPT) as STATUSISSUE,
                if($sign = 1, STATUSRECEIPT, STATUSISSUE) as STATUSRECEIPT
            )
            from copied
            """,
            {"at": at, "sign": sign},
        )
    journal.execute(
        """
        create or replace temp table shift as
        select b.RECID, c.units
        from (select ITEMID, INVENTDIMID, sum(QTY) as units from copied group by all) as c
        inner join (select distinct RECID, ITEMID, INVENTDIMID from j_INVENTSUM) as b
            using (ITEMID, INVENTDIMID)
        """
    )
    _shift_balances(journal, night)
    return f"{order} is posted twice: {lines} lines, {units:.0f} units, reversed in two nights"


def _use_unknown_code(journal: Journal, night: date) -> str:
    """The chain starts to assemble sets, so a kind of movement turns up that nobody planned for."""
    row = journal.execute(
        "select min(RECID) from j_INVENTTRANSORIGIN where night = ? and REFERENCECATEGORY <> ?",
        [night, STATEMENT_ORDERS],
    ).fetchall()
    if row[0][0] is None:
        raise SimulationError(f"nothing but sales is posted on {night}, so no code is changed")
    journal.execute(
        "update j_INVENTTRANSORIGIN set REFERENCECATEGORY = ? where RECID = ?",
        [PRODUCTION, row[0][0]],
    )
    return f"a movement has reference category {PRODUCTION}, production, which has no meaning yet"


def _correct_old_day(journal: Journal, night: date) -> str:
    """Somebody finds a mistake from two months ago and posts the correction with the old date."""
    day = night - timedelta(days=CORRECTED_DAYS_BACK)
    row = journal.execute(
        """
        select ITEMID, INVENTDIMID, RECID
        from j_INVENTSUM
        group by all
        -- Then and ever after there is more than what is taken away.
        having min(night) < $night and min(PHYSICALINVENT) >= 2
        order by RECID
        limit 1
        """,
        {"night": night},
    ).fetchall()
    if not row:
        raise SimulationError("no balance has always been large enough to correct")
    item, dimension, balance = row[0]
    journal.execute(
        """
        insert into j_INVENTTRANSORIGIN by name
        select
            $night as night, 'I' as op, $night + interval 1 hour as moment,
            max(RECID) + 1 as RECID, 1 as RECVERSION, 'LOT-CNT-' || $night as INVENTTRANSID,
            $item as ITEMID, $counting as REFERENCECATEGORY, 'CNT-' || $night as REFERENCEID
        from j_INVENTTRANSORIGIN
        """,
        {"night": night, "item": item, "counting": COUNTING},
    )
    journal.execute(
        """
        insert into j_INVENTTRANS by name
        select
            $night as night, 'I' as op, $night + interval 1 hour as moment,
            max(RECID) + 1 as RECID, 1 as RECVERSION,
            (select max(RECID) from j_INVENTTRANSORIGIN) as INVENTTRANSORIGIN,
            $item as ITEMID, $dimension as INVENTDIMID, -1 as QTY, 1 as STATUSISSUE,
            0 as STATUSRECEIPT, $day::timestamp as DATEPHYSICAL, $day::timestamp as DATEFINANCIAL,
            $day::timestamp as DATEINVENT, $day::timestamp as DATEEXPECTED,
            $night + interval 1 hour as MODIFIEDDATETIME
        from j_INVENTTRANS
        """,
        {"night": night, "item": item, "dimension": dimension, "day": day},
    )
    journal.execute(
        "create or replace temp table shift as select ? as RECID, -1 as units", [balance]
    )
    _shift_balances(journal, night)
    # This one is right, so nobody undoes it.
    journal.execute(
        "update j_INVENTSUM as b"
        " set RECEIVED = b.RECEIVED - 1, PHYSICALINVENT = b.PHYSICALINVENT - 1"
        " from shift as s where s.RECID = b.RECID and b.night >= ?",
        [night + timedelta(days=NIGHTS_UNTIL_REPAIRED)],
    )
    return (
        f"one unit of {item} at {dimension} is written off as of {day}; the chain's truth does not"
        " know of it, so `axd sim judge` calls its days wrong from then on"
    )


def _close_inventory(journal: Journal, night: date) -> str:
    """The month is closed: AX touches every movement of it, and no quantity changes."""
    month = night - timedelta(days=31)
    journal.execute(
        """
        insert into j_INVENTTRANS by name
        select t.* replace (
            $night as night, 'U' as op, $night + interval 90 minute as moment,
            t.RECVERSION + 1 as RECVERSION, $night + interval 90 minute as MODIFIEDDATETIME
        )
        from j_INVENTTRANS as t
        where t.night < $night and t.DATEFINANCIAL >= $month and t.DATEFINANCIAL < $night
        qualify
            row_number() over (partition by t.RECID order by t.night desc, t.moment desc) = 1
            and t.op <> 'D'
            and t.RECID not in (select RECID from j_INVENTTRANS where night = $night)
        """,
        {"night": night, "month": month},
    )
    count = journal.execute(
        "select count(*) from j_INVENTTRANS where night = ? and moment = ? + interval 90 minute",
        [night, night],
    ).fetchall()
    return f"the inventory close touched {count[0][0]} movements and changed no quantity"


def _lose_clock(journal: Journal, night: date) -> str:
    """The battery of a till is empty, and it dates its receipts back to the first day of 2000."""
    journal.execute(
        """
        create or replace temp table wrong as
        select RECID, STORE
        from j_RETAILTRANSACTIONSALESTRANS
        where
            night = $night and op = 'I' and TRANSDATE = $day
            and STORE = (
                select min(STORE) from j_RETAILTRANSACTIONSALESTRANS
                where night = $night and op = 'I' and TRANSDATE = $day
            )
        """,
        {"night": night, "day": night - timedelta(days=1)},
    )
    journal.execute(
        "update j_RETAILTRANSACTIONSALESTRANS as r set TRANSDATE = timestamp '2000-01-01'"
        " from wrong as w where w.RECID = r.RECID"
    )
    ((lines, store),) = journal.execute("select count(*), min(STORE) from wrong").fetchall()
    return f"store {store} dated its {lines} receipt lines of yesterday 2000-01-01"


def _process_assortments(journal: Journal, night: date) -> str:
    """AX deletes the lines of its assortments to write them anew. The landing comes in between."""
    journal.execute(
        """
        create or replace temp table gone as
        select *
        from j_RETAILASSORTMENTLOOKUP
        where night <= $night
        qualify
            row_number() over (partition by RECID order by night desc, moment desc) = 1
            and op <> 'D'
            and RECID % 3 > 0
        """,
        {"night": night},
    )
    for op, first_seen, hour in (("D", night, 4), ("I", night + timedelta(days=1), 6)):
        journal.execute(
            """
            insert into j_RETAILASSORTMENTLOOKUP by name
            select * replace ($op as op, $first_seen as night, $night + to_hours($hour) as moment)
            from gone
            """,
            {"op": op, "first_seen": first_seen, "night": night, "hour": hour},
        )
    ((lines,),) = journal.execute("select count(*) from gone").fetchall()
    return f"{lines} lines are missing from the assortments, and will be back by six"


def _archive(journal: Journal, night: date) -> str:
    """Old papers go to an archive: AX deletes the rows, and its balances stay as they are."""
    before = night - timedelta(days=ARCHIVED_AFTER_DAYS)
    archived = 0
    for table, is_done in ARCHIVED.items():
        ((rows,),) = journal.execute(
            f"""
            insert into j_{table} by name
            select * replace ('D' as op, $night as night, $night + interval 3 hour as moment)
            from j_{table}
            -- The journal goes on after this night, and what still changes is not done.
            qualify
                row_number() over (partition by RECID order by night desc, moment desc) = 1
                and night < $night
                and op <> 'D'
                and {is_done}
            """,  # noqa: S608
            {"night": night, "before": before},
        ).fetchall()
        archived += rows
    return f"AX has archived {archived:,} posted rows from before {before}"


def _nothing_in_ax(said: str) -> Callable[[Journal, date], str]:
    """A fault that is not in the rows of AX: the world's state carries it."""
    return lambda _journal, _night: said


FAULTS = {
    "balance-drift": Fault("InventSum disagrees with the ledger for two nights", _drift_balance),
    "double-posting": Fault("a till statement is posted twice, then reversed", _post_twice),
    "unknown-code": Fault("a movement has a type nobody has given a meaning", _use_unknown_code),
    "late-correction": Fault("a write-off dated two months back is posted", _correct_old_day),
    "inventory-close": Fault("AX touches a month of movements, changing nothing", _close_inventory),
    "half-assortment": Fault(
        "AX is writing its assortments anew while they are read", _process_assortments
    ),
    "lost-clock": Fault("the tills of a store date their receipts 2000-01-01", _lose_clock),
    "archived-papers": Fault("AX archives what was posted more than four weeks ago", _archive),
    "lost-changes": Fault(
        "SQL Server has dropped the history of changes since the last landing",
        _nothing_in_ax("the changes since the last landing are gone"),
    ),
    "carrier-down": Fault(
        "the carrier answers 503 all night", _nothing_in_ax("the carrier does not answer")
    ),
}
