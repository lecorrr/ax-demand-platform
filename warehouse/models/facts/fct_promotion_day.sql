-- Items on promotion, day by day, from the first day of trade to as far ahead as the planners look, as
-- known last night. When two offers meet, the customer gets the better one.
select
    promotions.item_id,
    calendar.day as business_day,
    promotions.offer_id,
    promotions.discount_percent
from {{ ref('stg_ax__promotions') }} as promotions
inner join (
    {{ all_days(
        "(select min(business_day) from " ~ ref('fct_store_day') ~ ")",
        "(select " ~ add_days('max(business_day)', 7 * var('horizon_weeks'))
        ~ " from " ~ ref('fct_store_day') ~ ")"
    ) }}
) as calendar
    on calendar.day >= promotions.first_day
    and calendar.day <= promotions.last_day
where {{ is_current('promotions') }}
qualify row_number() over (
    partition by promotions.item_id, calendar.day
    order by promotions.discount_percent desc, promotions.offer_id
) = 1
