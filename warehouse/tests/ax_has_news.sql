{{ config(
    severity='error',
    meta={'runbook': 'ax-stands-still', 'dagster': {'ref': {'name': 'fct_store_day'}}}
) }}
-- Some shop sells something every day but New Year's. When no till has been heard from for two days,
-- what is read is a copy of AX that nobody writes to any more, or this machine's clock is ahead.
with told as (

    select
        max(case when is_reported then business_day end) as last_reported_day,
        max(business_day) as last_business_day
    from {{ ref('fct_store_day') }}

)

select last_reported_day, last_business_day
from told
where last_reported_day is null or last_reported_day <= {{ add_days('last_business_day', -2) }}
