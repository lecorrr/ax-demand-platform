-- The first night a store's tills were heard from for a day. Without it, no sales would look the same
-- as no report.
with reports as (

    select location_id, business_day, known_from, is_recorded, false as is_assumed
    from {{ ref('stg_ax__till_lines') }}
    -- Somebody who trains at the till of a closed store reports nothing.
    where is_sale
    union all
    -- A day without a single sale still has a statement. AX keeps only the moment of its last change,
    -- so of one that was posted before the first landing nobody knows when it was made. It is taken
    -- as made on the night after, and counts only where nothing else that landing found can tell.
    select
        location_id,
        business_day,
        case
            when is_recorded or posted_on is null then known_from
            else {{ add_days('business_day', 1) }}
        end,
        is_recorded,
        not is_recorded and posted_on is not null
    from {{ ref('stg_ax__statements') }}

)

select
    location_id,
    business_day,
    coalesce(min(case when not is_assumed and not is_recorded then known_from end), min(known_from))
        as reported_on
from reports
group by location_id, business_day
