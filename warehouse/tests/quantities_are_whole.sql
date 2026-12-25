{{ config(
    meta={'runbook': 'fractional-quantity', 'dagster': {'ref': {'name': 'stg_ax__stock_transactions'}}}
) }}
-- The platform counts pieces. AX allows 1.5 of something, and rounding it would hide a mistake or an
-- item that is sold by the metre. Staging has rounded already, so this looks at the landed rows.
-- depends_on: {{ ref('stg_ax__stock_transactions') }}
select 'INVENTTRANS' as found_in, RECID as rec_id, QTY as quantity
from {{ source('ax', 'INVENTTRANS') }}
where QTY <> round(QTY)
union all
select 'RETAILTRANSACTIONSALESTRANS', RECID, QTY
from {{ source('ax', 'RETAILTRANSACTIONSALESTRANS') }}
where QTY <> round(QTY)
union all
select 'SALESLINE', RECID, QTYORDERED
from {{ source('ax', 'SALESLINE') }}
where QTYORDERED <> round(QTYORDERED)
