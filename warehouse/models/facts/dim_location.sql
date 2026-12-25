-- Places that hold stock, and since when stores have been open.
select
    locations.location_id,
    locations.location_name,
    locations.location_kind,
    openings.opened_on
from {{ ref('stg_ax__locations') }} as locations
left join {{ ref('int_openings') }} as openings
    on locations.location_id = openings.location_id
    and {{ is_current('openings') }}
