-- How much of an item a place had to sell at the start and the end of a business day, restored from
-- movements, as known last night.
{{ config(daily_table()) }}
select
    location_id,
    item_id,
    business_day,
    is_listed,
    opening_units,
    closing_units,
    availability
from {{ ref('int_stock_day_versions') }} as days
where {{ is_current('days') }}
