{{ config(
    severity='warn',
    meta={'runbook': 'statement-not-posted', 'dagster': {'ref': {'name': 'fct_store_day'}}}
) }}
-- Until its statement is posted, a store's sales are missing in AX's stock, and AX orders too little
-- for it. Three days are normal.
select location_id, business_day, statement_id
from {{ ref('fct_store_day') }}
where
    is_reported
    and statement_posted_on is null
    and business_day < (select {{ add_days('max(business_day)', -3) }} from {{ ref('fct_store_day') }})
