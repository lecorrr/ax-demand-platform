-- What customers bought and brought back, line by line, as each night knew it. A web order counts on
-- the day it is placed, and what is cancelled of it stops counting on the night that is known.
with sales as (

    select
        'till|' || cast(till_line_id as string) as sale_id,
        statement_id as document_id,
        'store' as channel,
        location_id,
        item_id,
        business_day,
        units_sold,
        units_returned,
        net_amount_uah,
        known_from,
        known_to
    from {{ ref('stg_ax__till_lines') }}
    where not is_voided
    union all
    select
        'web|' || cast(order_line_id as string) as sale_id,
        sales_order_id as document_id,
        'web' as channel,
        location_id,
        item_id,
        ordered_on as business_day,
        units - units_cancelled as units_sold,
        units_returned,
        net_amount_uah,
        known_from,
        known_to
    from {{ ref('stg_ax__web_order_lines') }}
    where units > units_cancelled or units_returned > 0

)

{{ merge_versions(
    'sales',
    'sale_id',
    [
        'channel', 'location_id', 'item_id', 'business_day', 'units_sold', 'units_returned',
        'net_amount_uah'
    ],
    last_known='document_id'
) }}
