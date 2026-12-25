{{ config(
    meta={'runbook': 'unknown-code', 'dagster': {'ref': {'name': 'stg_ax__stock_transactions'}}}
) }}
-- A kind of movement or a status that the seeds do not explain would silently drop out of the stock.
select
    transaction_id,
    document_id,
    item_id,
    units,
    movement_code,
    movement_type,
    status
from {{ ref('stg_ax__stock_transactions') }} as transactions
where {{ is_current('transactions') }} and (movement_type is null or status is null)
