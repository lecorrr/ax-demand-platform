{{ config(
    meta={'runbook': 'tills-differ-from-ledger', 'dagster': {'ref': {'name': 'stg_ax__till_lines'}}}
) }}
-- A posted statement puts its till sales into the ledger, once. Sales are counted from the tills and
-- the ledger's copy is left out, so the two must agree. Once a second posting is reversed, they do.
with tills as (

    select statements.statement_id, till_lines.item_id, sum(till_lines.units_sold) as units
    from {{ ref('stg_ax__till_lines') }} as till_lines
    inner join {{ ref('stg_ax__statements') }} as statements
        on till_lines.statement_id = statements.statement_id
    where
        {{ is_current('till_lines') }}
        and {{ is_current('statements') }}
        and statements.posted_on is not null
        and till_lines.is_sale
        and till_lines.units_sold > 0
    group by 1, 2

),

ledger as (

    select orders.statement_id, transactions.item_id, -sum(transactions.units) as units
    from {{ ref('stg_ax__stock_transactions') }} as transactions
    inner join {{ ref('stg_ax__sales_orders') }} as orders
        on transactions.document_id = orders.sales_order_id
        and orders.statement_id is not null
        and {{ is_current('orders') }}
    where
        {{ is_current('transactions') }}
        and transactions.is_sale
        and transactions.is_physical
    group by 1, 2

)

select
    coalesce(tills.statement_id, ledger.statement_id) as statement_id,
    coalesce(tills.item_id, ledger.item_id) as item_id,
    coalesce(tills.units, 0) as till_units,
    coalesce(ledger.units, 0) as ledger_units
from tills
full join ledger
    on tills.statement_id = ledger.statement_id
    and tills.item_id = ledger.item_id
where coalesce(tills.units, 0) <> coalesce(ledger.units, 0)
