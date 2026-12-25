-- Places that hold stock, and since when stores have been open.
select
    locations.location_id,
    locations.location_name,
    locations.location_kind,
    min(reports.business_day) as opened_on
from {{ ref('stg_ax__locations') }} as locations
left join {{ ref('int_reported_store_days') }} as reports
    on locations.location_id = reports.location_id
group by 1, 2, 3
