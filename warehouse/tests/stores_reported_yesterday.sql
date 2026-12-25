{{ config(
    severity='warn',
    meta={'runbook': 'store-did-not-report', 'dagster': {'ref': {'name': 'fct_store_day'}}}
) }}
-- A store whose tills have not been heard from has unknown sales, not zero sales. After two weeks
-- nothing more will come: the store was closed that day. One that carries nothing is closed for good.
select days.location_id, days.business_day
from {{ ref('fct_store_day') }} as days
where
    not days.is_reported
    and days.business_day
    > (select {{ add_days('max(business_day)', -14) }} from {{ ref('fct_store_day') }})
    and exists (
        select 1
        from {{ ref('fct_stock_daily') }} as stock
        where
            stock.location_id = days.location_id
            and stock.business_day = days.business_day
            and stock.is_listed
    )
