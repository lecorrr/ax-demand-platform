-- Whether a store's tills were heard from for a business day, and whether its statement is posted.
with openings as (

    select location_id, min(business_day) as opened_on
    from {{ ref('int_reported_store_days') }}
    group by location_id

),

calendar as (

    {{ all_days(
        "(select first_day from " ~ ref('int_nights') ~ " where purpose = 'last night')",
        "(select " ~ add_days('as_of', -1) ~ " from " ~ ref('int_nights') ~ " where purpose = 'last night')"
    ) }}

)

select
    openings.location_id,
    calendar.day as business_day,
    reports.reported_on is not null as is_reported,
    reports.reported_on,
    statements.statement_id,
    statements.posted_on as statement_posted_on
from openings
inner join calendar
    on calendar.day >= openings.opened_on
left join {{ ref('int_reported_store_days') }} as reports
    on openings.location_id = reports.location_id
    and calendar.day = reports.business_day
left join {{ ref('stg_ax__statements') }} as statements
    on openings.location_id = statements.location_id
    and calendar.day = statements.business_day
    and {{ is_current('statements') }}
