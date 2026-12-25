{{ config(
    meta={'runbook': 'unknown-place-or-item', 'dagster': {'ref': {'name': 'dim_item'}}}
) }}
-- Every row that moves stock or records a sale names a place and an item from the master data.
with used as (

    select 'ledger' as found_in, transaction_id as rec_id, location_id, item_id
    from {{ ref('stg_ax__stock_transactions') }} as transactions
    -- Goods on order may have no warehouse yet.
    where {{ is_current('transactions') }} and is_physical
    union all
    select 'till receipts', till_line_id, location_id, item_id
    from {{ ref('stg_ax__till_lines') }} as till_lines
    where {{ is_current('till_lines') }}
    union all
    select 'web orders', order_line_id, location_id, item_id
    from {{ ref('stg_ax__web_order_lines') }} as web_lines
    where {{ is_current('web_lines') }}

)

select used.found_in, used.rec_id, used.location_id, used.item_id
from used
left join {{ ref('dim_item') }} as items
    on used.item_id = items.item_id
where used.location_id is null or items.item_id is null
