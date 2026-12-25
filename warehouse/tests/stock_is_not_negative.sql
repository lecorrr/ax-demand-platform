{{ config(
    severity='warn',
    meta={'runbook': 'negative-stock', 'dagster': {'ref': {'name': 'fct_stock_daily'}}}
) }}
-- Less than nothing on the shelf means that a receipt is missing in AX, or was posted to another
-- store. Recent days only: older ones have been looked at.
select location_id, item_id, business_day, closing_units
from {{ ref('fct_stock_daily') }}
where
    closing_units < 0
    and business_day >= (select {{ add_days('max(business_day)', -7) }} from {{ ref('fct_stock_daily') }})
