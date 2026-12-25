-- When each store opened, as each night knew it: the first day its tills have told of. A day that is
-- told of late can move it back.
with told as (

    select location_id, reported_on, min(business_day) as first_day
    from {{ ref('int_reported_store_days') }}
    group by location_id, reported_on

),

openings as (

    select
        location_id,
        reported_on,
        min(first_day) over (
            partition by location_id order by reported_on rows unbounded preceding
        ) as opened_on
    from told

),

changes as (

    select location_id, opened_on, min(reported_on) as known_from
    from openings
    group by location_id, opened_on

)

select
    location_id,
    opened_on,
    known_from,
    coalesce(lead(known_from) over (partition by location_id order by known_from), {{ forever() }})
        as known_to
from changes
