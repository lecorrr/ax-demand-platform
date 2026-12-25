-- Promotions of the weeks ahead, as planned on the morning of a snapshot.
with planned_days as (

    select
        nights.as_of,
        promotions.item_id,
        calendar.day as business_day,
        max(promotions.discount_percent) as discount_percent
    from {{ ref('int_nights') }} as nights
    inner join {{ ref('stg_ax__promotions') }} as promotions
        on {{ known_on('nights.as_of', 'promotions') }}
        and promotions.last_day >= nights.as_of
        and promotions.first_day < {{ add_days('nights.as_of', 7 * var('horizon_weeks')) }}
    inner join (
        {{ all_days(
            "(select min(as_of) from " ~ ref('int_nights') ~ ")",
            "(select " ~ add_days('max(as_of)', 7 * var('horizon_weeks')) ~ " from " ~ ref('int_nights') ~ ")"
        ) }}
    ) as calendar
        on calendar.day between promotions.first_day and promotions.last_day
        and calendar.day >= nights.as_of
    where nights.purpose = 'snapshot'
    group by 1, 2, 3

)

select
    as_of,
    item_id,
    {{ week_start('business_day') }} as week_start,
    count(*) as promotion_days,
    {{ money('max(discount_percent)') }} as planned_discount_percent
from planned_days
where business_day < {{ add_days('as_of', 7 * var('horizon_weeks')) }}
group by 1, 2, 3
