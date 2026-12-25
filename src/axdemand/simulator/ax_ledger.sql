-- From what happened in the chain to the rows Dynamics AX would hold about it.
--
-- Every AX table gets a journal: one row per change, with the night that is the first to see it.
-- The state of a table on a night is the last change of each RECID up to that night.
-- The tables `stores`, `items`, `prices`, `promotions` and `ev_...` come from ax_rows.py, which
-- runs this file first, then ax_sales.sql and ax_masters.sql.
-- `getvariable('opens')` is the first business day; days are counted from it.

create macro day_date(day) as getvariable('opens') + cast(day as integer);
-- AX keeps moments in UTC. People work, and documents are dated, in Kyiv time.
create macro moment_at(day, clock) as
    timezone('UTC', timezone('Europe/Kyiv', day_date(day) + cast(clock as interval)));
create macro first_night(moment) as
    cast(timezone('Europe/Kyiv', timezone('UTC', moment)) - interval 5 hour as date) + 1;
create macro no_date() as timestamp '1900-01-01';
create macro stamp(day) as cast(day_date(day) as timestamp);
create macro rec_id(number) as 5637144576 + cast(number as bigint);
-- AX sets RECVERSION to 1 on insert and to a random number on every update.
create macro rec_version(op, id, moment) as
    case when op = 'I' then 1 else cast(hash(id, moment) % 2147483000 + 2 as integer) end;
create macro amount(number) as cast(number as decimal(32, 16));
create macro spread(share, a, b, c) as hash(a, b, c) % 1000 < share * 1000;

-- Not from AX: the nights that began with a trouble, see faults.py.
create table troubles (night date primary key, fault varchar not null, what varchar not null);

-- Prices -------------------------------------------------------------------------------------

create table price_day as
select
    d.day,
    p.item,
    p.price as list_price,
    coalesce(o.percent, 0) as percent,
    round(p.price * (1 - coalesce(o.percent, 0) / 100.0), 2) as price
from (select unnest(range(getvariable('day_count'))) as day) as d
inner join prices as p on p.quarter = d.day // 91
left join promotions as o on o.item = p.item and d.day between o.first_day and o.last_day;

-- Inventory dimensions: each store has a shelf and a bin for returned goods ---------------------

create table places as
select
    location,
    bin,
    'DIM-' || lpad(cast(row_number() over (order by location, bin) as varchar), 6, '0') as dim
from (
    select code as location, unnest(['', 'RETURN']) as bin from stores
    union all
    select unnest(['DC01', 'TRANSIT']) as location, '' as bin
);

-- The inventory ledger ---------------------------------------------------------------------------
-- One row per state of an inventory transaction. `lot` groups the transactions of one order line.

create table ledger (
    key varchar, lot varchar, category integer, reference varchar, item bigint, location varchar,
    bin varchar, units bigint, issue integer, receipt integer, physical timestamp,
    financial timestamp, inventoried timestamp, expected timestamp, moment timestamp, op varchar
);

insert into ledger
select
    'O|' || s.location || '|' || e.item, 'O|' || s.location || '|' || e.item,
    4, 'OPENING', e.item, s.location, '', e.units, 0, 1,
    stamp(-1), stamp(-1), stamp(-1), stamp(-1), moment_at(-1, '12:00:00'), 'I'
from ev_opening as e
inner join (select store, code as location from stores union all select -1, 'DC01') as s
    on s.store = e.store;

-- A posted statement turns the till receipts of a day into one sales order per store.
create table statement as
select
    d.store,
    s.code,
    s.till_number,
    d.day,
    d.tills_late,
    moment_at(d.day + d.tills_late, '22:30:00') as tills_at,
    moment_at(d.day + 1 + d.statement_late, '02:00:00') as posted_at,
    'ST-' || s.code || '-' || strftime(day_date(d.day), '%y%m%d') as statement_id
from ev_store_day as d
inner join stores as s on s.store = d.store;

-- Calculated on the night after the tills are in; posted then, or days later when it is held up.
create table j_RETAILSTATEMENTTABLE as
select
    first_night(moment) as night, op, moment, rec_id(number) as RECID,
    rec_version(op, number, moment) as RECVERSION, statement_id as STATEMENTID,
    till_number as STOREID, stamp(day) as STATEMENTDATE, if(moment = posted_at, cast(posted_at as date), no_date()) as POSTEDDATE,
    moment as MODIFIEDDATETIME
from (
    select *, 'I' as op, calculated_at as moment from (
        select
            *, row_number() over (order by day, store) as number,
            moment_at(day + 1 + tills_late, '02:00:00') as calculated_at
        from statement
    )
    union all
    select *, 'U', posted_at from (
        select
            *, row_number() over (order by day, store) as number,
            moment_at(day + 1 + tills_late, '02:00:00') as calculated_at
        from statement
    )
    where posted_at > calculated_at
);

create table statement_line as
select p.*, t.item, t.units, 'sale' as kind
from ev_till_sale as t inner join statement as p on p.store = t.store and p.day = t.day
union all
select p.*, r.item, -r.units, 'return'
from ev_return as r inner join statement as p on p.store = r.store and p.day = r.day;

insert into ledger
select
    'S|' || statement_id || '|' || item || '|' || kind,
    'S|' || statement_id || '|' || item || '|' || kind,
    0, 'SO-' || statement_id, item, code, if(kind = 'return', 'RETURN', ''), -units,
    if(kind = 'sale', 1, 0), if(kind = 'return', 1, 0),
    stamp(day), stamp(day), no_date(), stamp(day), posted_at, 'I'
from statement_line;

-- A web order reserves its unit at once. Collected, it is sold; given up, its row is deleted.
create table web_order as
select
    s.code, e.day, e.item, e.wait, e.cancelled = 1 as cancelled,
    'WEB-' || lpad(cast(row_number() over (
        order by e.day, e.store, e.item, e.wait, e.cancelled
    ) as varchar), 8, '0') as sales_id,
    moment_at(e.day, '12:00:00') + to_minutes(cast(hash(e.day, e.store, e.item) % 240 as integer))
        as ordered_at,
    if(
        e.cancelled = 1,
        moment_at(e.day + e.wait, '09:00:00'),
        moment_at(e.day + e.wait, '19:00:00')
    ) as closed_at
from ev_web_order as e
inner join stores as s on s.store = e.store;

insert into ledger
select
    'W|' || sales_id, 'W|' || sales_id, 0, sales_id, item, code, '', -1, 4, 0,
    no_date(), no_date(), no_date(), stamp(day), ordered_at, 'I'
from web_order
union all
select
    'W|' || sales_id, 'W|' || sales_id, 0, sales_id, item, code, '', -1, if(cancelled, 4, 1), 0,
    if(cancelled, no_date(), stamp(day + wait)), if(cancelled, no_date(), stamp(day + wait)),
    no_date(), stamp(day), closed_at, if(cancelled, 'D', 'U')
from web_order;

-- A transfer: ordered, shipped the next day into transit, received by the store.
create table transfer as
select
    e.*,
    s.code,
    'TR-' || s.code || '-' || strftime(day_date(e.day), '%y%m%d') as transfer_id,
    moment_at(e.day, '19:30:00') as ordered_at,
    moment_at(e.day + 1, '17:00:00') as shipped_at,
    moment_at(e.arrives, '09:00:00') as arrived_at,
    -- When the receipt is posted, and on which date.
    if(e.paper = 0, moment_at(e.arrives, '09:00:00'), moment_at(e.arrives + e.late, '11:00:00'))
        as received_at,
    if(e.paper = 1, e.arrives + e.late, e.arrives) as received_on
from ev_transfer as e
inner join stores as s on s.store = e.store;

insert into ledger
-- out of the warehouse
select
    'T|' || transfer_id || '|' || item || '|a', 'T|' || transfer_id || '|' || item || '|ship',
    21, transfer_id, item, 'DC01', '', -units, 4, 0,
    no_date(), no_date(), no_date(), stamp(day + 1), ordered_at, 'I'
from transfer
union all
select
    'T|' || transfer_id || '|' || item || '|a', 'T|' || transfer_id || '|' || item || '|ship',
    21, transfer_id, item, 'DC01', '', -units, 1, 0,
    stamp(day + 1), stamp(day + 1), no_date(), stamp(day + 1), shipped_at, 'U'
from transfer
union all
-- into transit and out of it again
select
    'T|' || transfer_id || '|' || item || '|b', 'T|' || transfer_id || '|' || item || '|ship',
    21, transfer_id, item, 'TRANSIT', '', units, 0, 1,
    stamp(day + 1), stamp(day + 1), no_date(), stamp(day + 1), shipped_at, 'I'
from transfer
union all
select
    'T|' || transfer_id || '|' || item || '|c', 'T|' || transfer_id || '|' || item || '|receive',
    22, transfer_id, item, 'TRANSIT', '', -units, 6, 0,
    no_date(), no_date(), no_date(), stamp(day + 3), shipped_at, 'I'
from transfer
union all
select
    'T|' || transfer_id || '|' || item || '|c', 'T|' || transfer_id || '|' || item || '|receive',
    22, transfer_id, item, 'TRANSIT', '', -units, 1, 0,
    stamp(received_on), stamp(received_on), no_date(), stamp(day + 3), received_at, 'U'
from transfer
union all
-- into the store: ordered, sometimes registered by a scanner before the note is posted, received
select
    'T|' || transfer_id || '|' || item || '|d', 'T|' || transfer_id || '|' || item || '|receive',
    22, transfer_id, item, code, '', units, 0, 5,
    no_date(), no_date(), no_date(), stamp(day + 3), ordered_at, 'I'
from transfer
union all
select
    'T|' || transfer_id || '|' || item || '|d', 'T|' || transfer_id || '|' || item || '|receive',
    22, transfer_id, item, code, '', units, 0, 3,
    no_date(), no_date(), stamp(arrives), stamp(day + 3), arrived_at, 'U'
from transfer
where paper = 1
union all
select
    'T|' || transfer_id || '|' || item || '|d', 'T|' || transfer_id || '|' || item || '|receive',
    22, transfer_id, item, code, '', units, 0, 1,
    stamp(received_on), stamp(received_on), if(paper = 1, stamp(arrives), no_date()),
    stamp(day + 3), received_at, 'U'
from transfer;

-- A purchase for the warehouse: ordered, received, invoiced. AX never hears of a delay.
create table purchase as
select
    e.*,
    'PO-' || lpad(cast(row_number() over (order by e.day, e.item) as varchar), 7, '0') as purchase_id
from ev_purchase as e;

insert into ledger
select
    'P|' || purchase_id, 'P|' || purchase_id, 3, purchase_id, item, 'DC01', '', units, 0, 5,
    no_date(), no_date(), no_date(), stamp(promised), moment_at(day, '16:00:00'), 'I'
from purchase
union all
select
    'P|' || purchase_id, 'P|' || purchase_id, 3, purchase_id, item, 'DC01', '', units, 0, 2,
    stamp(arrives), no_date(), no_date(), stamp(promised), moment_at(arrives, '08:00:00'), 'U'
from purchase
union all
select
    'P|' || purchase_id, 'P|' || purchase_id, 3, purchase_id, item, 'DC01', '', units, 0, 1,
    stamp(arrives), stamp(arrives + invoiced_after), no_date(), stamp(promised),
    moment_at(arrives + invoiced_after, '15:00:00'), 'U'
from purchase;

-- Counting corrections, dated on the day of the count and posted up to five days later.
insert into ledger
select
    'C|' || s.code || '|' || e.day || '|' || e.item, 'C|' || s.code || '|' || e.day || '|' || e.item,
    13, 'CNT-' || s.code || '-' || strftime(day_date(e.day), '%y%m%d'), e.item, s.code, '',
    e.units, 1, 0, stamp(e.day), stamp(e.day), no_date(), stamp(e.day),
    moment_at(e.day + e.late, '21:30:00'), 'I'
from ev_count as e
inner join stores as s on s.store = e.store
union all
-- Returned goods leaving for the service centre.
select
    'R|' || s.code || '|' || e.day || '|' || e.item, 'R|' || s.code || '|' || e.day || '|' || e.item,
    4, 'SRV-' || s.code || '-' || strftime(day_date(e.day), '%y%m%d'), e.item, s.code, 'RETURN',
    -e.units, 1, 0, stamp(e.day), stamp(e.day), no_date(), stamp(e.day),
    moment_at(e.day, '16:00:00'), 'I'
from ev_returns_cleared as e
inner join stores as s on s.store = e.store;

create table lot as
select
    lot, any_value(category) as category, any_value(reference) as reference,
    any_value(item) as item, min(moment) as moment,
    row_number() over (order by min(moment), lot) as number
from ledger
group by lot;

create table transaction_number as
select key, row_number() over (order by min(moment), key) as number from ledger group by key;

create table j_INVENTTRANSORIGIN as
select
    first_night(l.moment) as night, 'I' as op, l.moment,
    rec_id(l.number) as RECID, 1 as RECVERSION,
    'LOT-' || lpad(cast(l.number as varchar), 9, '0') as INVENTTRANSID,
    i.code as ITEMID, l.category as REFERENCECATEGORY, l.reference as REFERENCEID
from lot as l
inner join items as i on i.item = l.item;

create table j_INVENTTRANS as
select
    first_night(s.moment) as night, s.op, s.moment,
    rec_id(n.number) as RECID, rec_version(s.op, n.number, s.moment) as RECVERSION,
    rec_id(l.number) as INVENTTRANSORIGIN, i.code as ITEMID, p.dim as INVENTDIMID,
    amount(s.units) as QTY, s.issue as STATUSISSUE, s.receipt as STATUSRECEIPT,
    s.physical as DATEPHYSICAL, s.financial as DATEFINANCIAL, s.inventoried as DATEINVENT,
    s.expected as DATEEXPECTED, s.moment as MODIFIEDDATETIME
from ledger as s
inner join transaction_number as n on n.key = s.key
inner join lot as l on l.lot = s.lot
inner join items as i on i.item = s.item
inner join places as p on p.location = s.location and p.bin = s.bin;
