-- Items on promotion, day by day, planned days included, as known last night. When two offers meet,
-- the customer gets the better one.
select
    promotions.item_id,
    calendar.day as business_day,
    promotions.offer_id,
    promotions.discount_percent
from {{ ref('stg_ax__promotions') }} as promotions
inner join (
    {{ all_days(
        "(select min(first_day) from " ~ ref('stg_ax__promotions') ~ ")",
        "(select max(last_day) from " ~ ref('stg_ax__promotions') ~ ")"
    ) }}
) as calendar
    on calendar.day >= promotions.first_day
    and calendar.day <= promotions.last_day
where {{ is_current('promotions') }}
qualify row_number() over (
    partition by promotions.item_id, calendar.day
    order by promotions.discount_percent desc, promotions.offer_id
) = 1
