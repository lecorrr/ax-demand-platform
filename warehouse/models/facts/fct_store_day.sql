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

),

-- A day has more than one statement when receipts came after the first was calculated. It is posted
-- when all of them are, and one that is not is the one to look for.
statements as (

    select
        location_id,
        business_day,
        coalesce(max(case when posted_on is null then statement_id end), max(statement_id))
            as statement_id,
        case when count(posted_on) = count(*) then max(posted_on) end as posted_on
    from {{ ref('stg_ax__statements') }} as versions
    where {{ is_current('versions') }}
    group by location_id, business_day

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
left join statements
    on openings.location_id = statements.location_id
    and calendar.day = statements.business_day
