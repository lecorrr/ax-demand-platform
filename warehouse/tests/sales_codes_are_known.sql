{{ config(meta={'runbook': 'unknown-code', 'dagster': {'ref': {'name': 'stg_ax__till_lines'}}}) }}
-- A receipt or an order of a kind that the seeds do not explain counts as a sale, and may be none.
select
    'RETAILTRANSACTIONSALESTRANS.TRANSACTIONSTATUS' as code_in,
    lines.status_code as code,
    count(*) as how_many
from {{ ref('stg_ax__till_lines') }} as lines
where
    {{ is_current('lines') }}
    and not exists (
        select 1 from {{ ref('till_statuses') }} as known where known.code = lines.status_code
    )
group by lines.status_code
union all
select 'SALESTABLE.SALESTYPE', orders.type_code, count(*)
from {{ ref('stg_ax__sales_orders') }} as orders
where
    {{ is_current('orders') }}
    and not exists (
        select 1 from {{ ref('sales_order_types') }} as known where known.code = orders.type_code
    )
group by orders.type_code
