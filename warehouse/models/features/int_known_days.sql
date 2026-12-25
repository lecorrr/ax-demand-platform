-- The 52 weeks before each snapshot, day by day, as that night knew them. A view: it says the same
-- days again for every snapshot, and nobody needs all of them at once.
{{ config(materialized='view') }}
select
    nights.as_of,
    days.location_id,
    days.item_id,
    days.business_day,
    days.is_listed,
    days.units_sold,
    days.closing_units,
    days.availability,
    case when days.is_listed and days.availability in ('in_stock', 'sold_out') then 1 else 0 end
        as available_days
from {{ ref('int_nights') }} as nights
inner join {{ ref('int_stock_day_versions') }} as days
    on {{ known_on('nights.as_of', 'days') }}
    and days.business_day >= nights.first_day
where nights.purpose = 'snapshot'
