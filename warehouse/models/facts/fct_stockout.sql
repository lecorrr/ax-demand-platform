-- Unbroken runs of days on which a store should have had an item and had none, with an estimate of
-- the sales that were missed: what the item usually sells there on a day it can be bought.
with days as (

    select
        stock.location_id,
        stock.item_id,
        stock.business_day,
        stock.availability,
        coalesce(sales.units_sold, 0) as units_sold,
        row_number() over (
            partition by stock.location_id, stock.item_id, stock.availability
            order by stock.business_day
        ) as number_in_state
    from {{ ref('fct_stock_daily') }} as stock
    left join {{ ref('fct_sales_daily') }} as sales
        on stock.location_id = sales.location_id
        and stock.item_id = sales.item_id
        and stock.business_day = sales.business_day
    where stock.is_listed

),

runs as (

    select
        location_id,
        item_id,
        min(business_day) as first_day,
        max(business_day) as last_day,
        count(*) as days
    from days
    where availability = 'out_of_stock'
    -- Consecutive days in one state keep the same distance to their number.
    group by location_id, item_id, {{ add_days('business_day', '-number_in_state') }}

),

usual as (

    select
        runs.location_id,
        runs.item_id,
        runs.first_day,
        sum(days.units_sold) as units_sold,
        count(*) as days_available
    from runs
    inner join days
        on runs.location_id = days.location_id
        and runs.item_id = days.item_id
        and days.business_day >= {{ add_days('runs.first_day', -91) }}
        and days.business_day < runs.first_day
    where days.availability in ('in_stock', 'sold_out')
    group by 1, 2, 3

),

present as (

    select max(business_day) as last_business_day from days

)

select
    runs.location_id,
    runs.item_id,
    runs.first_day,
    runs.last_day,
    runs.days,
    runs.last_day < present.last_business_day as is_over,
    {{ rate('usual.units_sold', 'usual.days_available') }} as usual_units_per_day,
    {{ rate('runs.days * usual.units_sold', 'usual.days_available') }} as estimated_missed_units
from runs
cross join present
left join usual
    on runs.location_id = usual.location_id
    and runs.item_id = usual.item_id
    and runs.first_day = usual.first_day
