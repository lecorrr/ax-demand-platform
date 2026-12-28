-- Lines of web orders and returns. AX also makes sales orders out of till receipts when a statement is
-- posted; those carry a statement number and are left out here, or every till sale would count twice.
with lines as (

    {{ row_versions(
        'SALESLINE',
        [
            'SALESID', 'ITEMID', 'INVENTDIMID', 'INVENTTRANSID', 'QTYORDERED', 'LINEAMOUNT',
            'SALESSTATUS', 'CREATEDDATETIME', 'MODIFIEDDATETIME'
        ],
        first_known=first_night_after('CREATEDDATETIME')
    ) }}

),

ordered as (

    select
        lines.rec_id,
        orders.sales_order_id,
        lines.ITEMID,
        {{ code('lines.INVENTDIMID') }} as place_id,
        {{ code('lines.INVENTTRANSID') }} as lot_id,
        lines.LINEAMOUNT,
        lines.SALESSTATUS,
        coalesce(orders.turned_on, {{ kyiv_day('lines.CREATEDDATETIME') }}) as ordered_on,
        lines.MODIFIEDDATETIME,
        -- Below zero on an order that brings goods back.
        {{ pieces('lines.QTYORDERED') }} as quantity,
        greatest(lines.known_from, orders.known_from) as known_from,
        least(lines.known_to, orders.known_to) as known_to,
        lines.first_seen,
        lines.is_recorded
    from lines
    inner join {{ ref('stg_ax__sales_orders') }} as orders
        on {{ code('lines.SALESID') }} = orders.sales_order_id
        and {{ known_together('lines', 'orders') }}
    where orders.statement_id is null and {{ is_goods('lines.ITEMID') }}

),

given_up as (

    {{ gone('ordered', 'rec_id') }}

),

web_lines as (

    select *, {{ kyiv_day('MODIFIEDDATETIME') }} as closed_on
    from ordered
    union all
    -- A line that nobody wants any more is deleted, or its order made a draft again, and AX can be set
    -- to delete every line once it is invoiced. Each is closed (3) with what was delivered.
    select
        rec_id,
        sales_order_id,
        ITEMID,
        place_id,
        lot_id,
        LINEAMOUNT,
        3 as SALESSTATUS,
        ordered_on,
        MODIFIEDDATETIME,
        quantity,
        gone_on as known_from,
        back_on as known_to,
        gone_on as first_seen,
        true as is_recorded,
        case
            when SALESSTATUS in (2, 3, 4) then {{ kyiv_day('MODIFIEDDATETIME') }}
            else {{ add_days('gone_on', -1) }}
        end as closed_on
    from given_up

),

-- A line that was closed with less than was ordered keeps the ordered quantity. What was delivered is
-- in the ledger, under the line's lot.
delivered as (

    select
        web_lines.rec_id,
        web_lines.known_from,
        {{ pieces('-sum(transactions.units)') }} as quantity
    from web_lines
    inner join {{ ref('stg_ax__stock_transactions') }} as transactions
        on web_lines.lot_id = transactions.lot_id
        and transactions.is_physical
        and {{ known_on('web_lines.first_seen', 'transactions') }}
    group by 1, 2

),

closed as (

    select
        web_lines.*,
        case
            when web_lines.SALESSTATUS = 4 then 0
            when web_lines.SALESSTATUS not in (2, 3) then web_lines.quantity
            when web_lines.quantity > 0
                then least(web_lines.quantity, greatest(coalesce(delivered.quantity, 0), 0))
            else greatest(web_lines.quantity, least(coalesce(delivered.quantity, 0), 0))
        end as quantity_left
    from web_lines
    left join delivered
        on web_lines.rec_id = delivered.rec_id
        and web_lines.known_from = delivered.known_from

),

endings as (

    select
        *,
        case
            when quantity_left = quantity or is_recorded then known_from
            else greatest(known_from, least(first_seen, {{ first_night_after('MODIFIEDDATETIME') }}))
        end as end_known_from
    from closed

),

-- What the first landing found cancelled had been an order like any other until then.
versions as (

    select
        rec_id,
        sales_order_id,
        ITEMID,
        place_id,
        LINEAMOUNT,
        ordered_on,
        closed_on,
        quantity,
        case when is_ended then quantity_left else quantity end as quantity_left,
        case when is_ended then end_known_from else known_from end as known_from,
        case when is_ended then known_to else end_known_from end as known_to
    from endings
    inner join (select true as is_ended union all select false) as sides
        on is_ended or known_from < end_known_from

)

select
    versions.rec_id as order_line_id,
    versions.sales_order_id,
    places.location_id,
    {{ code('versions.ITEMID') }} as item_id,
    greatest(versions.quantity, 0) as units,
    greatest(versions.quantity, 0) - greatest(versions.quantity_left, 0) as units_cancelled,
    greatest(-versions.quantity_left, 0) as units_returned,
    -- Rounded in whole kopecks: DuckDB divides in binary fractions, where half a kopeck is exact and
    -- 0.005 is not.
    {{ money(
        'round(100 * versions.LINEAMOUNT * versions.quantity_left / nullif(versions.quantity, 0)) / 100'
    ) }} as net_amount_uah,
    versions.ordered_on,
    case when versions.quantity_left <> versions.quantity then versions.closed_on end as cancelled_on,
    versions.known_from,
    versions.known_to
from versions
left join {{ ref('stg_ax__places') }} as places
    on versions.place_id = places.place_id
