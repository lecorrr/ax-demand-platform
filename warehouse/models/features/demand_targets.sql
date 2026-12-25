-- What each listed series sold in each full week, and on how many days it could be bought. These are
-- the numbers a forecast is trained on and compared with.
--
-- `settled_on` is the first night that knew the week as it is now. A backtest that pretends to live
-- on night N may use only weeks settled by N.
with weeks as (

    select
        stock.location_id,
        stock.item_id,
        {{ week_start('stock.business_day') }} as week_start,
        count(*) as listed_days,
        sum(case when stock.availability in ('in_stock', 'sold_out') then 1 else 0 end)
            as available_days,
        sum(case when stock.availability = 'sold_out' then 1 else 0 end) as sold_out_days,
        sum(case when stock.availability = 'not_reported' then 1 else 0 end) as unreported_days,
        sum(coalesce(sales.units_sold, 0)) as units_sold
    from {{ ref('fct_stock_daily') }} as stock
    left join {{ ref('fct_sales_daily') }} as sales
        on stock.location_id = sales.location_id
        and stock.item_id = sales.item_id
        and stock.business_day = sales.business_day
    where stock.is_listed
    group by 1, 2, 3

),

changes as (

    -- The last night on which something was learnt about a day of a series.
    select
        location_id,
        item_id,
        {{ week_start('stock_day') }} as week_start,
        max(case when {{ is_current('versions') }} then known_from else known_to end) as last_change
    from {{ ref('int_movement_versions') }} as versions
    group by 1, 2, 3

),

reports as (

    select location_id, {{ week_start('business_day') }} as week_start, max(reported_on) as last_report
    from {{ ref('int_reported_store_days') }}
    group by 1, 2

),

settled as (

    -- A correction of any earlier week moves the stock of all the weeks after it.
    select
        weeks.location_id,
        weeks.item_id,
        weeks.week_start,
        max(changes.last_change) as last_change
    from weeks
    left join changes
        on weeks.location_id = changes.location_id
        and weeks.item_id = changes.item_id
        and changes.week_start <= weeks.week_start
    group by 1, 2, 3

)

select
    weeks.location_id,
    weeks.item_id,
    weeks.week_start,
    weeks.listed_days,
    {{ pieces('weeks.available_days') }} as available_days,
    {{ pieces('weeks.sold_out_days') }} as sold_out_days,
    {{ pieces('weeks.unreported_days') }} as unreported_days,
    {{ pieces('weeks.units_sold') }} as weekly_units_sold,
    greatest(
        {{ add_days('weeks.week_start', 7) }},
        coalesce(settled.last_change, weeks.week_start),
        coalesce(reports.last_report, weeks.week_start)
    ) as settled_on
from weeks
inner join settled
    on weeks.location_id = settled.location_id
    and weeks.item_id = settled.item_id
    and weeks.week_start = settled.week_start
left join reports
    on weeks.location_id = reports.location_id
    and weeks.week_start = reports.week_start
-- The week that has not ended yet is left out.
where {{ add_days('weeks.week_start', 7) }} <= (
    select as_of from {{ ref('int_nights') }} where purpose = 'last night'
)
