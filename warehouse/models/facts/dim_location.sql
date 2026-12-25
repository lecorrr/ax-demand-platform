-- Places that hold stock: stores, the warehouse, and goods on the road between them.
select
    places.location_id,
    places.location_name,
    places.location_kind,
    min(reports.business_day) as opened_on
from {{ ref('stg_ax__places') }} as places
left join {{ ref('int_reported_store_days') }} as reports
    on places.location_id = reports.location_id
where places.bin = ''
group by 1, 2, 3
