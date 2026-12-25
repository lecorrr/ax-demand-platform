"""Rows that every AX in use has and the invented chain does not. None of them changes a number."""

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
        RECID + 1000000 as RECID, 'D-' || SALESID as SALESID, RECID % 2 as SALESTYPE
    )
    from j_SALESTABLE where RECID % 5 = 0;

    insert into j_SALESLINE by name
    select lines.* replace (RECID + 2000000 as RECID, 'D-' || SALESID as SALESID)
    from j_SALESLINE as lines
    where 'D-' || SALESID in (select SALESID from j_SALESTABLE);
"""


NO_SALES = """
    -- Receipts that were cancelled, put on hold, or typed in the training mode.
    insert into j_RETAILTRANSACTIONSALESTRANS by name
    select * replace (
        RECID + 3000000 as RECID,
        LINENUM + 200 as LINENUM,
        4 + RECID % 3 as TRANSACTIONSTATUS,
        '' as STATEMENTID
    )
    from j_RETAILTRANSACTIONSALESTRANS where RECID % 7 = 0;

    -- The tills of every store were tried out before it opened, and before the chain had AX.
    insert into j_RETAILTRANSACTIONSALESTRANS by name
    select tried.* replace (
        RECID + 4000000 + n as RECID,
        getvariable('first_day') + n * interval 1 day as TRANSDATE,
        getvariable('first_day') + n * interval 1 day + interval 12 hour as CREATEDDATETIME,
        6 as TRANSACTIONSTATUS,
        '' as STATEMENTID
    )
    from
        (
            select * from j_RETAILTRANSACTIONSALESTRANS
            qualify RECID = min(RECID) over (partition by STORE)
        ) as tried,
        unnest([-5000, 0, 30]) as days(n);
"""

OTHER_CLOCKS = """
    -- For a while one of the tills in a store had lost its clock.
    update j_RETAILTRANSACTIONSALESTRANS set TRANSDATE = timestamp '2000-01-01'
    where
        RECID % 5 = 0
        and TRANSDATE between timestamp '2025-12-01' and timestamp '2025-12-31'
        and CREATEDDATETIME < TRANSDATE + interval 1 day;
"""

STATEMENTS = """
    -- A day whose statement was calculated a second time, for receipts that came late.
    insert into j_RETAILSTATEMENTTABLE by name
    select * replace (RECID + 1000000 as RECID, 'A-' || STATEMENTID as STATEMENTID)
    from j_RETAILSTATEMENTTABLE where RECID % 4 = 0;
"""

ASSORTMENTS = """
    -- The assortments are processed again, and AX writes the same lines under other numbers.
    create temp table lines as
    select * replace (
        getvariable('next_night') as night, getvariable('next_night') - interval 6 hour as moment
    )
    from (
        select * from j_RETAILASSORTMENTLOOKUP where night < getvariable('next_night')
        qualify row_number() over (partition by RECID order by night desc, moment desc) = 1
    )
    where op <> 'D';

    update j_RETAILASSORTMENTLOOKUP set RECID = RECID + 1000000
    where night >= getvariable('next_night');

    insert into j_RETAILASSORTMENTLOOKUP by name select * replace ('D' as op) from lines;

    insert into j_RETAILASSORTMENTLOOKUP by name
    select * replace ('I' as op, RECID + 1000000 as RECID) from lines;

    -- A line can also take a product out: here each of them, for a month before it was put in.
    insert into j_RETAILASSORTMENTLOOKUP by name
    select * replace (
        RECID + 3000000 as RECID,
        1 as LINETYPE,
        VALIDFROM - interval 40 day as VALIDFROM,
        VALIDFROM - interval 10 day as VALIDTO
    )
    from j_RETAILASSORTMENTLOOKUP;
"""

OFFERS = """
    -- An item entered twice in an offer, and a weaker offer for the same days.
    insert into j_RETAILPERIODICDISCOUNTLINE by name
    select * replace (RECID + 1000000 as RECID) from j_RETAILPERIODICDISCOUNTLINE;

    insert into j_RETAILPERIODICDISCOUNT by name
    select * replace (RECID + 2000000 as RECID, OFFERID || '-2' as OFFERID)
    from j_RETAILPERIODICDISCOUNT;

    insert into j_RETAILPERIODICDISCOUNTLINE by name
    select * replace (
        RECID + 2000000 as RECID,
        OFFERID || '-2' as OFFERID,
        DISCOUNTPERCENTORVALUE - 1 as DISCOUNTPERCENTORVALUE
    )
    from j_RETAILPERIODICDISCOUNTLINE;
"""

PRICES = """
    -- A dearer price from long ago that nobody has closed.
    insert into j_PRICEDISCTABLE by name
    select * replace (
        RECID + 1000000 as RECID,
        AMOUNT * 10 as AMOUNT,
        timestamp '1900-01-01' as FROMDATE,
        timestamp '1900-01-01' as TODATE
    )
    from j_PRICEDISCTABLE where RECID % 2 = 0;
"""

OTHER_CASE = """
    -- To AX web-1 and WEB-1 are one number, and what is typed or imported comes in any case.
    update j_SALESLINE set SALESID = lower(SALESID) || ' ', INVENTTRANSID = lower(INVENTTRANSID)
    where RECID % 3 = 0;
    update j_RETAILSALESTABLE set STATEMENTID = lower(STATEMENTID) where RECID % 3 = 1;
    update j_RETAILTRANSACTIONSALESTRANS set STATEMENTID = lower(STATEMENTID) || ' '
    where STATEMENTID <> '' and RECID % 3 = 0;
    update j_RETAILPERIODICDISCOUNTLINE set OFFERID = lower(OFFERID) where RECID % 2 = 0;
    update j_INVENTTRANSORIGIN set REFERENCEID = lower(REFERENCEID) where RECID % 3 = 0;
    update j_INVENTTRANS set INVENTDIMID = lower(INVENTDIMID) || ' ' where RECID % 5 = 0;
    update shipment set purchase_id = lower(purchase_id) || ' ';
"""

TWO_SHIPMENTS = """
    -- A purchase that comes in two parts on one day, and a part that was called off.
    insert into shipment by name
    select * replace (shipment_id || '-B' as shipment_id, 1 as units) from shipment
    qualify row_number() over (partition by shipment_id order by moment desc) = 1;

    insert into shipment by name
    select * replace (shipment_id || '-0' as shipment_id, 0 as units, eta + 30 as eta) from shipment
    where shipment_id like '%-B';
"""


EVERYDAY = (
    SERIAL_NUMBERS,
    SERVICES,
    DRAFTS,
    NO_SALES,
    OTHER_CLOCKS,
    STATEMENTS,
    ASSORTMENTS,
    OFFERS,
    PRICES,
    OTHER_CASE,
    TWO_SHIPMENTS,
)


def add_everyday_rows(world: World) -> None:
    with world.open_journal(to_change=True) as journal:
        journal.execute(f"set variable next_night = date '{world.next_night()}'")
        journal.execute(
            "set variable first_day ="
            " (select min(TRANSDATE)::date from j_RETAILTRANSACTIONSALESTRANS)"
        )
        for rows in EVERYDAY:
            journal.execute(rows)
