{{ config(
    severity='warn',
    meta={'runbook': 'posted-rows-gone', 'dagster': {'ref': {'name': 'stg_ax__stock_transactions'}}}
) }}
-- Posted rows that AX has let go of in the last two weeks. They still count here.
with recent as (

    select {{ add_days('max(_night)', -14) }} as first_night from {{ source('ax', 'landed_tables') }}

),

posted as (

    select 'INVENTTRANS' as ax_table, stock_day as business_day, gone_since
    from {{ ref('stg_ax__stock_transactions') }}
    union all
    select 'RETAILTRANSACTIONSALESTRANS', business_day, gone_since
    from {{ ref('stg_ax__till_lines') }}
    union all
    select 'RETAILSTATEMENTTABLE', business_day, gone_since
    from {{ ref('stg_ax__statements') }}

)

select
    posted.ax_table,
    posted.gone_since,
    count(*) as row_count,
    min(posted.business_day) as first_day,
    max(posted.business_day) as last_day
from posted
inner join recent
    on posted.gone_since >= recent.first_night
group by posted.ax_table, posted.gone_since
