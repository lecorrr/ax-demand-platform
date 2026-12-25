-- The nights that stock and features are worked out for, and the first day each looks at.
--   last night   everything as it is known now, over the whole history
--   snapshots    the first Monday of each month before the first landing, and every Monday since
with landed as (

    select
        min(_night) as first_night,
        max(_night) as last_night
    from {{ source('ax', 'landed_tables') }}

),

found as (

    -- The first landing, or in a chain that had not opened yet the night that first knew of a store.
    select greatest(landed.first_night, min(openings.known_from)) as night
    from landed
    cross join {{ ref('int_openings') }} as openings
    group by landed.first_night

),

history as (

    -- As it was known then. Every published snapshot is counted from this day, and what comes to light
    -- later must not move it.
    select min(openings.opened_on) as first_business_day
    from found
    inner join {{ ref('int_openings') }} as openings
        on {{ known_on('found.night', 'openings') }}

),

mondays as (

    select
        calendar.day as as_of,
        landed.first_night
    from landed
    cross join history
    inner join ({{ all_days("date '2015-01-01'", "date '2050-01-01'") }}) as calendar
        on calendar.day >= {{ add_days('history.first_business_day', var('days_before_first_snapshot')) }}
        and calendar.day <= landed.last_night
    where calendar.day = {{ week_start('calendar.day') }}

)

select
    'last night' as purpose,
    landed.last_night as as_of,
    history.first_business_day as first_day,
    true as is_recorded
from landed
cross join history
union all
select
    'snapshot' as purpose,
    as_of,
    {{ add_days('as_of', -7 * var('history_weeks')) }} as first_day,
    -- What an earlier night knew was not recorded then. It is worked out from AX's own dates.
    as_of >= first_night as is_recorded
from mondays
where as_of >= first_night or extract(day from as_of) <= 7
