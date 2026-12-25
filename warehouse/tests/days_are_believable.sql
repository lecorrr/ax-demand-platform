{{ config(
    warn_if='> 0',
    error_if='>= 500',
    limit=500,
    meta={'runbook': 'impossible-date', 'dagster': {'ref': {'name': 'stg_ax__till_lines'}}}
) }}
-- What came in the last two weeks with a day that cannot be true. It counts on the day before it was
-- first known. That is right for a till that has lost its clock and for a slip of the finger. It would
-- be wrong for old documents that somebody imports, and those come in hundreds.
with recent as (

    select {{ add_days('max(_night)', -14) }} as first_night from {{ source('ax', 'landed_tables') }}

),

days as (

    select
        'RETAILTRANSACTIONSALESTRANS' as ax_table,
        till_line_id as rec_id,
        location_id,
        item_id,
        stated_on,
        business_day as counted_on,
        known_from
    from {{ ref('stg_ax__till_lines') }} as lines
    where {{ is_current('lines') }} and is_sale
    union all
    select 'INVENTTRANS', transaction_id, location_id, item_id, stated_on, stock_day, known_from
    from {{ ref('stg_ax__stock_transactions') }} as transactions
    where {{ is_current('transactions') }} and is_physical
    union all
    select 'RETAILSTATEMENTTABLE', statement_rec_id, location_id, null, stated_on, business_day, known_from
    from {{ ref('stg_ax__statements') }} as statements
    where {{ is_current('statements') }}

)

select days.ax_table, days.rec_id, days.location_id, days.item_id, days.stated_on, days.counted_on
from days
inner join recent
    on days.known_from >= recent.first_night
where days.stated_on is distinct from days.counted_on
