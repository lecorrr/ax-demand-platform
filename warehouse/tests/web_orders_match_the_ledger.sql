{{ config(
    meta={'runbook': 'tills-differ-from-ledger', 'dagster': {'ref': {'name': 'stg_ax__web_order_lines'}}}
) }}
-- A web order is counted from its order line; the ledger must hold the same units for it, reserved or
-- sold, and nothing for what was cancelled.
with web as (

    select sales_order_id, item_id, sum(units - units_cancelled - units_returned) as units
    from {{ ref('stg_ax__web_order_lines') }} as web_lines
    where {{ is_current('web_lines') }}
    group by 1, 2

),

ledger as (

    select transactions.document_id as sales_order_id, transactions.item_id, -sum(transactions.units) as units
    from {{ ref('stg_ax__stock_transactions') }} as transactions
    inner join {{ ref('stg_ax__sales_orders') }} as orders
        on transactions.document_id = orders.sales_order_id
        and orders.statement_id is null
        and {{ is_current('orders') }}
    where {{ is_current('transactions') }} and transactions.movement_type = 'sales order'
    group by 1, 2

)

select
    coalesce(web.sales_order_id, ledger.sales_order_id) as sales_order_id,
    coalesce(web.item_id, ledger.item_id) as item_id,
    coalesce(web.units, 0) as ordered_units,
    coalesce(ledger.units, 0) as ledger_units
from web
full join ledger
    on web.sales_order_id = ledger.sales_order_id
    and web.item_id = ledger.item_id
where coalesce(web.units, 0) <> coalesce(ledger.units, 0)
