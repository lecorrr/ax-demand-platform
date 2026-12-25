-- Receipts and sales orders, from the lots of ax_ledger.sql.

-- Till receipts ----------------------------------------------------------------------------------

create table receipt_line as
select
    l.*, u.unit,
    -- The day too: a store that was offline sends two days at once.
    row_number() over (
        order by l.tills_at, l.store, l.day, l.kind, l.item, u.unit, l.voided
    ) as number,
    -- One line in eighty has the item typed in lower case. AX does not mind.
    if(spread(0.0125, l.day, l.store, l.item), lower(i.code), i.code) as item_id,
    36000 + hash(l.day, l.store, l.item, u.unit) % 39000 as sold_at,
    p.price, p.list_price
from (
    select *, false as voided from statement_line
    union all
    -- The cashier rang up the wrong item and voided the line.
    select *, true from statement_line where kind = 'sale' and spread(0.01, day, item, store)
) as l
cross join lateral (select unnest(range(abs(l.units))) as unit) as u
inner join items as i on i.item = l.item
inner join price_day as p on p.day = l.day and p.item = l.item;

create table j_RETAILTRANSACTIONSALESTRANS as
select
    first_night(moment) as night, op, moment,
    rec_id(number) as RECID, rec_version(op, number, moment) as RECVERSION,
    code || '-T1-' || lpad(cast(number as varchar), 9, '0') as TRANSACTIONID, amount(1) as LINENUM,
    rec_id(store + 1) as CHANNEL, till_number as STORE, till_number || '-T1' as TERMINALID,
    item_id as ITEMID,
    amount(if(kind = 'sale', -1, 1)) as QTY, amount(price) as PRICE,
    amount(if(kind = 'sale', -1, 1) * round(price / 1.2, 2)) as NETAMOUNT,
    amount(list_price - price) as DISCAMOUNT, stamp(day) as TRANSDATE,
    cast(sold_at as integer) as TRANSTIME, if(voided, 1, 0) as TRANSACTIONSTATUS,
    STATEMENTID, tills_at as CREATEDDATETIME, moment as MODIFIEDDATETIME
from (
    select *, 'I' as op, tills_at as moment, '' as STATEMENTID from receipt_line
    union all
    select *, 'U', posted_at, statement_id from receipt_line
);

-- Sales orders: web orders, and the ones a posted statement makes out of till receipts ------------

create table sales_order as
select
    *, row_number() over (order by created_at, sales_id) as number
from (
    select distinct
        'SO-' || statement_id as sales_id, statement_id, posted_at as created_at,
        cast(null as timestamp) as closed_at, 3 as final_status
    from statement_line
    union all
    select sales_id, '', ordered_at, closed_at, if(cancelled, 4, 3) from web_order
);

create table j_SALESTABLE as
select
    first_night(moment) as night, op, moment, rec_id(number) as RECID,
    rec_version(op, number, moment) as RECVERSION, sales_id as SALESID, 3 as SALESTYPE,
    status as SALESSTATUS, created_at as CREATEDDATETIME, moment as MODIFIEDDATETIME
from (
    select *, 'I' as op, created_at as moment, if(closed_at is null, final_status, 1) as status
    from sales_order
    union all
    select *, 'U', closed_at, final_status from sales_order where closed_at is not null
);

create table j_RETAILSALESTABLE as
select
    first_night(created_at) as night, 'I' as op, created_at as moment, rec_id(number) as RECID,
    1 as RECVERSION, rec_id(number) as SALESTABLE, statement_id as STATEMENTID
from sales_order;

create table sales_line as
select
    *, row_number() over (order by created_at, sales_id, item, units) as number
from (
    select
        'SO-' || l.statement_id as sales_id, 'S|' || l.statement_id || '|' || l.item || '|' || l.kind
            as lot, l.code, if(l.kind = 'return', 'RETURN', '') as bin, l.item, l.units, l.day,
        l.posted_at as created_at, cast(null as timestamp) as closed_at, 3 as final_status
    from statement_line as l
    union all
    select
        sales_id, 'W|' || sales_id, code, '', item, 1, day, ordered_at, closed_at,
        if(cancelled, 4, 3)
    from web_order
);

create table j_SALESLINE as
select
    first_night(s.moment) as night, s.op, s.moment, rec_id(s.number) as RECID,
    rec_version(s.op, s.number, s.moment) as RECVERSION, s.sales_id as SALESID,
    amount(row_number() over (partition by s.sales_id, s.op order by s.number)) as LINENUM,
    i.code as ITEMID, p.dim as INVENTDIMID,
    'LOT-' || lpad(cast(l.number as varchar), 9, '0') as INVENTTRANSID,
    amount(s.units) as QTYORDERED, amount(d.price) as SALESPRICE,
    amount(s.units * round(d.price / 1.2, 2)) as LINEAMOUNT, s.status as SALESSTATUS,
    s.created_at as CREATEDDATETIME, s.moment as MODIFIEDDATETIME
from (
    select *, 'I' as op, created_at as moment, if(closed_at is null, final_status, 1) as status
    from sales_line
    union all
    select *, 'U', closed_at, final_status from sales_line where closed_at is not null
) as s
inner join items as i on i.item = s.item
inner join lot as l on l.lot = s.lot
inner join places as p on p.location = s.code and p.bin = s.bin
inner join price_day as d on d.day = s.day and d.item = s.item;
