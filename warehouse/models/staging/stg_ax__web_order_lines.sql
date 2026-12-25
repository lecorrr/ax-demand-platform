-- Lines of web orders. AX also makes sales orders out of till receipts when a statement is posted;
-- those carry a statement number and are left out here, or every till sale would count twice.
with lines as (

    {{ row_versions(
        'SALESLINE',
        [
            'SALESID', 'ITEMID', 'INVENTDIMID', 'QTYORDERED', 'LINEAMOUNT', 'SALESSTATUS',
            'CREATEDDATETIME', 'MODIFIEDDATETIME'
        ],
        first_known='case when SALESSTATUS = 4 then ' ~ first_night_after('MODIFIEDDATETIME')
            ~ ' else ' ~ first_night_after('CREATEDDATETIME') ~ ' end'
    ) }}

),

web_lines as (

    select
        lines.rec_id as order_line_id,
        lines.SALESID as sales_order_id,
        places.location_id,
        {{ code('lines.ITEMID') }} as item_id,
        {{ pieces('greatest(lines.QTYORDERED, 0)') }} as units,
        -- A return is an order of less than nothing.
        {{ pieces('greatest(-lines.QTYORDERED, 0)') }} as units_returned,
        {{ money('lines.LINEAMOUNT') }} as net_amount_uah,
        {{ kyiv_day('lines.CREATEDDATETIME') }} as ordered_on,
        lines.SALESSTATUS = 4 as is_cancelled,
        case when lines.SALESSTATUS = 4 then {{ kyiv_day('lines.MODIFIEDDATETIME') }} end
            as cancelled_on,
        lines.SALESSTATUS = 1 as is_open,
        {{ first_night_after('lines.CREATEDDATETIME') }} as first_seen,
        lines.known_from,
        lines.known_to,
        lines.is_recorded
    from lines
    inner join {{ ref('stg_ax__sales_orders') }} as orders
        on lines.SALESID = orders.sales_order_id
    left join {{ ref('stg_ax__places') }} as places
        on lines.INVENTDIMID = places.place_id
    where orders.statement_id is null and {{ is_goods('lines.ITEMID') }}

)

select
    order_line_id,
    sales_order_id,
    location_id,
    item_id,
    units,
    units_returned,
    net_amount_uah,
    ordered_on,
    is_cancelled,
    cancelled_on,
    is_open,
    known_from,
    known_to
from web_lines
union all
-- The first landing found this order already cancelled. Until then it was an order like any other.
select
    order_line_id,
    sales_order_id,
    location_id,
    item_id,
    units,
    units_returned,
    net_amount_uah,
    ordered_on,
    false as is_cancelled,
    cast(null as date) as cancelled_on,
    true as is_open,
    first_seen as known_from,
    known_from as known_to
from web_lines
where is_cancelled and not is_recorded and first_seen < known_from
