-- Everything that changed how much there is to sell, as each night knew it. Sales come from the
-- tills and the web orders, because the ledger hears of them only when a statement is posted or an
-- order is collected. All other goods come from the ledger.
with movements as (

    select
        'ledger|' || cast(transaction_id as string) as movement_id,
        -- Goods moved even when nobody has said yet what this kind of movement means.
        coalesce(movement_type, 'code ' || cast(movement_code as string)) as movement_type,
        document_id,
        location_id,
        item_id,
        stock_day,
        units,
        known_from,
        known_to
    from {{ ref('stg_ax__stock_transactions') }}
    where
        is_physical
        and is_for_sale
        -- The ledger's copy of sales. Goods brought back and put on the shelf again do count.
        and not is_sale
    union all
    select
        'till|' || cast(till_line_id as string),
        'till sale',
        statement_id,
        location_id,
        item_id,
        business_day,
        -units_sold,
        known_from,
        known_to
    from {{ ref('stg_ax__till_lines') }}
    where not is_voided and units_sold > 0
    union all
    -- A web order takes its unit off the shelf when it is placed, not when it is collected. What comes
    -- back on a return order is in the ledger.
    select
        'web|' || cast(order_line_id as string),
        'web order',
        sales_order_id,
        location_id,
        item_id,
        ordered_on,
        -units,
        known_from,
        known_to
    from {{ ref('stg_ax__web_order_lines') }}
    where units > 0
    union all
    select
        'web back|' || cast(order_line_id as string),
        'web order cancelled',
        sales_order_id,
        location_id,
        item_id,
        cancelled_on,
        units_cancelled,
        known_from,
        known_to
    from {{ ref('stg_ax__web_order_lines') }}
    where units_cancelled > 0

)

{{ merge_versions(
    'movements',
    'movement_id',
    ['movement_type', 'location_id', 'item_id', 'stock_day', 'units'],
    last_known='document_id'
) }}
