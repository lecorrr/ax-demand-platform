"""Rows that every AX in use has and the invented chain does not. None may change a number."""

import shutil
from pathlib import Path

import duckdb
from support import Chain

from axdemand.simulator.world import World

SERIAL_NUMBERS = """
    -- A dimension number for every serial number: here three for each shelf, and half the ledger.
    insert into j_INVENTDIM by name
    select dims.* replace (RECID + 100 * n as RECID, INVENTDIMID || '-SN' || n as INVENTDIMID)
    from j_INVENTDIM as dims, range(1, 4) as numbers(n);

    update j_INVENTTRANS set INVENTDIMID = INVENTDIMID || '-SN' || (RECID % 3 + 1)
    where RECID % 2 = 0;

    -- The combination that names nothing.
    insert into j_INVENTDIM by name
    select * replace (999 as RECID, 'AllBlank' as INVENTDIMID, '' as INVENTLOCATIONID)
    from j_INVENTDIM limit 1;

    -- A store that keeps all its goods in bins.
    update j_INVENTDIM set WMSLOCATIONID = 'A-01'
    where INVENTLOCATIONID = 'S002' and WMSLOCATIONID = '';
"""

SERVICES = """
    -- A warranty is sold at the till and a delivery on the web, and neither has ever had stock.
    insert into j_INVENTTABLE by name
    select items.* replace (RECID + 100 * n as RECID, 'SRV-' || n as ITEMID, 2 as ITEMTYPE)
    from j_INVENTTABLE as items, range(1, 3) as numbers(n) where ITEMID like 'PHO%';

    insert into j_RETAILTRANSACTIONSALESTRANS by name
    select * replace (RECID + 1000000 as RECID, LINENUM + 100 as LINENUM, 'SRV-1' as ITEMID)
    from j_RETAILTRANSACTIONSALESTRANS where RECID % 5 = 0;

    insert into j_SALESLINE by name
    select * replace (
        RECID + 1000000 as RECID, LINENUM + 100 as LINENUM, 'SRV-2' as ITEMID, '' as INVENTTRANSID
    )
    from j_SALESLINE where RECID % 3 = 0;

    -- What an older AX called a bill of materials is an item like others.
    update j_INVENTTABLE set ITEMTYPE = 1 where ITEMID like 'TVS%';
"""

DRAFTS = """
    -- Every fifth order was drafted first, as a journal or a quotation that nobody deleted.
    insert into j_SALESTABLE by name
    select * replace (
        RECID + 1000000 as RECID, 'DRAFT-' || SALESID as SALESID, RECID % 2 as SALESTYPE
    )
    from j_SALESTABLE where RECID % 5 = 0;

    insert into j_SALESLINE by name
    select lines.* replace (RECID + 2000000 as RECID, 'DRAFT-' || SALESID as SALESID)
    from j_SALESLINE as lines
    where 'DRAFT-' || SALESID in (select SALESID from j_SALESTABLE);
"""

EVERYDAY = (SERIAL_NUMBERS, SERVICES, DRAFTS)


def test_everyday_rows_change_no_number(built: Chain, tiny_world: World, tmp_path: Path) -> None:
    folder = tmp_path / "data"
    shutil.copytree(tiny_world.folder, folder / "sim")
    chain = Chain.at(folder)
    with chain.platform.world.open_journal(to_change=True) as journal:
        for rows in EVERYDAY:
            journal.execute(rows)
    chain.land_until(built.platform.night)
    assert chain.build() == []
    assert _changed_tables(chain, built) == {}


def _changed_tables(chain: Chain, other: Chain) -> dict[str, int]:
    """The tables others read that are not the same in both, with the number of rows that differ."""
    with duckdb.connect() as connection:
        for name, one in (("one", chain), ("other", other)):
            connection.execute(f"attach '{one.platform.warehouse.database}' as {name} (read_only)")
        names = connection.execute(
            """
            select table_name from duckdb_tables()
            where
                database_name = 'one'
                and regexp_matches(table_name, '^(fct|dim|demand|promotion)_')
            """
        ).fetchall()
        assert len(names) > 10
        changed = {}
        for (name,) in names:
            a, b = f"from one.{name}", f"from other.{name}"
            ((rows,),) = connection.execute(
                f"""
                select
                    (select count(*) from ((select * {a}) except all (select * {b})))
                    + (select count(*) from ((select * {b}) except all (select * {a})))
                """
            ).fetchall()
            if rows:
                changed[name] = rows
        return changed
