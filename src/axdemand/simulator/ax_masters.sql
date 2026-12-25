-- Master data, the balance AX keeps beside its ledger, and the carrier's shipments.

-- Masters ----------------------------------------------------------------------------------------

create macro on_or_before_go_live(day) as
    greatest(day_date(day), getvariable('opens') - 400);

create table j_INVENTTABLE as
select
    on_or_before_go_live(launched - 60) as night, 'I' as op, moment_at(launched - 61, '10:00:00') as moment,
    rec_id(item + 1) as RECID, 1 as RECVERSION, code as ITEMID, 'ITEM ' || (item + 1) as NAMEALIAS,
    category as ITEMBUYERGROUPID, 0 as ITEMTYPE, rec_id(item + 1) as PRODUCT
from items;

create table j_INVENTDIM as
select
    getvariable('opens') - 400 as night, 'I' as op, cast(getvariable('opens') - 401 as timestamp) as moment,
    rec_id(row_number() over (order by dim)) as RECID, 1 as RECVERSION, dim as INVENTDIMID,
    'UA' as INVENTSITEID, location as INVENTLOCATIONID, bin as WMSLOCATIONID
from places;

create table j_INVENTLOCATION as
select
    getvariable('opens') - 400 as night, 'I' as op, cast(getvariable('opens') - 401 as timestamp) as moment,
    rec_id(row_number() over (order by location)) as RECID, 1 as RECVERSION,
    location as INVENTLOCATIONID,
    case location when 'DC01' then 'Distribution centre' when 'TRANSIT' then 'In transit'
        else 'Store ' || location end as NAME,
    'UA' as INVENTSITEID, if(location = 'TRANSIT', 2, 0) as INVENTLOCATIONTYPE
from (select distinct location from places);

create table j_RETAILCHANNELTABLE as
select
    getvariable('opens') - 400 as night, 'I' as op, cast(getvariable('opens') - 401 as timestamp) as moment,
    rec_id(store + 1) as RECID, 1 as RECVERSION, till_number as STORENUMBER, code as INVENTLOCATION,
    0 as CHANNELTYPE, rec_id(9000 + store) as OMOPERATINGUNITID
from stores
union all
-- The web store. It has no tills, and the warehouse it names is not its own.
select
    getvariable('opens') - 400, 'I', cast(getvariable('opens') - 401 as timestamp),
    rec_id(1000), 1, '', 'DC01', 1, rec_id(8999);

create table j_RETAILASSORTMENTLOOKUPCHANNELGROUP as
select
    getvariable('opens') - 400 as night, 'I' as op, cast(getvariable('opens') - 401 as timestamp) as moment,
    rec_id(store + 1) as RECID, 1 as RECVERSION, rec_id(range_width) as ASSORTMENTID,
    rec_id(9000 + store) as OMOPERATINGUNITID
from stores;

-- An assortment names its items when they are launched, and gets their last day two months ahead.
create table j_RETAILASSORTMENTLOOKUP as
select
    night, op, moment, rec_id(number) as RECID, rec_version(op, number, moment) as RECVERSION,
    rec_id(width) as ASSORTMENTID, rec_id(item + 1) as PRODUCTID, 0 as LINETYPE,
    stamp(launched) as VALIDFROM, if(op = 'I', timestamp '2154-12-31', stamp(ended)) as VALIDTO
from (
    select
        l.*, o.op,
        if(
            o.op = 'I', on_or_before_go_live(l.launched - 30), greatest(
                on_or_before_go_live(l.ended - 60), on_or_before_go_live(l.launched - 29)
            )
        ) as night,
        if(o.op = 'I', moment_at(l.launched - 31, '10:00:00'), moment_at(l.ended - 61, '10:00:00')) as moment
    from (
        select i.*, w.width, row_number() over (order by i.item, w.width) as number
        from items as i
        inner join (select unnest([0, 1, 2]) as width) as w on i.tier <= w.width
    ) as l
    cross join (select unnest(['I', 'U']) as op) as o
);

create table j_PRICEDISCTABLE as
select
    on_or_before_go_live(day) as night, op, moment_at(day - 1, '15:00:00') as moment, rec_id(number) as RECID,
    rec_version(op, number, day) as RECVERSION, 4 as RELATION, 0 as ITEMCODE, code as ITEMRELATION,
    2 as ACCOUNTCODE, amount(price) as AMOUNT, 'UAH' as CURRENCY, stamp(quarter * 91) as FROMDATE,
    if(op = 'I', no_date(), stamp((quarter + 1) * 91 - 1)) as TODATE
from (
    select
        p.quarter, p.price, i.code, o.op, row_number() over (partition by o.op order by p.item, p.quarter) as number,
        (p.quarter + if(o.op = 'I', 0, 1)) * 91 as day
    from prices as p
    inner join items as i on i.item = p.item
    cross join (select unnest(['I', 'U']) as op) as o
);

create table offer as
select *, row_number() over (order by entered, item, first_day) as number from promotions;

create table j_RETAILPERIODICDISCOUNT as
select
    greatest(first_night(moment_at(entered, '15:00:00')), getvariable('opens') - 400) as night,
    'I' as op, moment_at(entered, '15:00:00') as moment, rec_id(number) as RECID, 1 as RECVERSION,
    'OFFER-' || lpad(cast(number as varchar), 6, '0') as OFFERID,
    percent || '% off' as NAME, 1 as STATUS, 2 as PERIODICDISCOUNTTYPE,
    stamp(first_day) as VALIDFROM, stamp(last_day) as VALIDTO,
    moment_at(entered, '15:00:00') as CREATEDDATETIME
from offer;

create table j_RETAILPERIODICDISCOUNTLINE as
select
    greatest(first_night(moment_at(entered, '15:00:00')), getvariable('opens') - 400) as night,
    'I' as op, moment_at(entered, '15:00:00') as moment, rec_id(number) as RECID, 1 as RECVERSION,
    'OFFER-' || lpad(cast(number as varchar), 6, '0') as OFFERID, amount(1) as LINENUM,
    rec_id(number) as RETAILGROUPMEMBERLINE, amount(percent) as DISCOUNTPERCENTORVALUE
from offer;

create table j_RETAILGROUPMEMBERLINE as
select
    greatest(first_night(moment_at(entered, '15:00:00')), getvariable('opens') - 400) as night,
    'I' as op, moment_at(entered, '15:00:00') as moment, rec_id(number) as RECID, 1 as RECVERSION,
    rec_id(item + 1) as PRODUCT, cast(0 as bigint) as VARIANT, cast(0 as bigint) as CATEGORY
from offer;

-- The balance AX keeps beside the ledger: from the first landing on, a row when it changes ---------

create table balance as
with spans as (
    select
        ITEMID, INVENTDIMID, QTY, STATUSISSUE, STATUSRECEIPT, op, night,
        lead(night) over (partition by RECID order by moment, op) as until
    from j_INVENTTRANS
),
nights as (
    select getvariable('go_live') + cast(unnest(range(getvariable('nights'))) as integer) as night
)
select
    n.night, s.ITEMID, s.INVENTDIMID,
    amount(sum(s.QTY) filter (where s.STATUSISSUE = 1 or s.STATUSRECEIPT = 1)) as posted,
    amount(sum(s.QTY) filter (where s.STATUSRECEIPT = 2)) as received,
    amount(-sum(s.QTY) filter (where s.STATUSISSUE = 2)) as deducted,
    amount(sum(s.QTY) filter (where s.STATUSRECEIPT = 3)) as registered,
    amount(-sum(s.QTY) filter (where s.STATUSISSUE = 4)) as reserved
from nights as n
inner join spans as s on s.night <= n.night and (s.until is null or s.until > n.night) and s.op <> 'D'
group by n.night, s.ITEMID, s.INVENTDIMID;

create table j_INVENTSUM as
with filled as (
    select
        night, ITEMID, INVENTDIMID, coalesce(posted, 0) as POSTEDQTY, coalesce(received, 0) as RECEIVED,
        coalesce(deducted, 0) as DEDUCTED, coalesce(registered, 0) as REGISTERED,
        amount(0) as PICKED, coalesce(reserved, 0) as RESERVPHYSICAL,
        dense_rank() over (order by ITEMID, INVENTDIMID) as number
    from balance
),
compared as (
    select
        *,
        lag((POSTEDQTY, RECEIVED, DEDUCTED, REGISTERED, RESERVPHYSICAL)) over
            (partition by number order by night) as before
    from filled
)
select
    night, if(before is null, 'I', 'U') as op,
    timezone('UTC', timezone('Europe/Kyiv', night + interval 4 hour)) as moment, rec_id(number) as RECID,
    rec_version(if(before is null, 'I', 'U'), number, night) as RECVERSION, ITEMID, INVENTDIMID,
    POSTEDQTY, RECEIVED, DEDUCTED, REGISTERED, PICKED,
    amount(POSTEDQTY + RECEIVED - DEDUCTED + REGISTERED - PICKED) as PHYSICALINVENT,
    RESERVPHYSICAL, 0 as CLOSED
from compared
where before is null or before <> (POSTEDQTY, RECEIVED, DEDUCTED, REGISTERED, RESERVPHYSICAL);

-- The carrier's shipments: imported purchases only, and it does know of delays --------------------

create table shipment as
select
    'SHP-' || p.purchase_id as shipment_id, p.purchase_id, i.code as item_code, p.units,
    s.status, day_date(s.eta) as eta, s.moment
from purchase as p
inner join items as i on i.item = p.item
cross join lateral (
    select 'booked' as status, p.promised as eta, moment_at(p.day + 1, '10:00:00') as moment
    union all
    select 'delayed', p.arrives, moment_at(p.delay_told, '13:00:00') where p.arrives > p.promised
    union all
    select 'delivered', p.arrives, moment_at(p.arrives, '08:30:00')
) as s
where p.imported = 1;
