{{ config(
    severity='warn',
    meta={'runbook': 'store-did-not-report', 'dagster': {'ref': {'name': 'fct_store_day'}}}
) }}
-- A store whose tills have not been heard from has unknown sales, not zero sales.
select location_id, business_day
from {{ ref('fct_store_day') }}
where not is_reported
