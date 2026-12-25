-- One row per snapshot, series and week ahead, with everything the forecast may know about it.
-- The same query makes the rows a model is trained on and the rows it forecasts.
with year_average as (

    select
        as_of, category_id,
        sum(category_units_sold) / nullif(sum(category_available_days), 0) as units_per_day
    from demand_season
    where as_of in (select as_of from wanted)
    group by all

),

-- Each week of the last year against the year's average: 1.3 is a week that sold 30% more.
season as (

    select
        s.as_of, s.category_id, s.week_start,
        s.category_units_sold / nullif(s.category_available_days, 0) / nullif(y.units_per_day, 0)
            as week_index
    from demand_season as s
    inner join year_average as y using (as_of, category_id)

),

-- The same for the last quarter as a whole, to take the season out of its sales.
quarter as (

    select
        s.as_of, s.category_id,
        sum(s.category_units_sold) / nullif(sum(s.category_available_days), 0)
            / nullif(any_value(y.units_per_day), 0) as quarter_index
    from demand_season as s
    inner join year_average as y using (as_of, category_id)
    where s.week_start >= s.as_of - 91
    group by all

),

-- What this item sells a day in an average store. The average of its category counts as one unit
-- sold, which is all there is to go by for a new item and next to nothing for the others.
item_rates as (

    select
        f.*,
        (f.item_units_52w + 1)
        / (f.item_available_days_52w + 1 / greatest(coalesce(y.units_per_day, 0), 0.005)) as item_rate
    from demand_features as f
    left join year_average as y using (as_of, category_id)
    where f.as_of in (select as_of from wanted)

),

-- How much more or less of everything this store sells than the average one.
stores as (

    select
        *,
        coalesce(
            sum(units_52w) over store / nullif(sum(available_days_52w * item_rate) over store, 0), 1
        ) as store_index
    from item_rates
    window store as (partition by as_of, location_id)

),

-- What this item sells a day in this store. The bounds are for a store's first days: nothing sold
-- yet, or the crowd of an opening, would otherwise count for the whole year.
usual as (

    select
        *,
        greatest(item_rate * least(greatest(store_index, 0.1), 5), 0.005) as usual_rate
    from stores

),

expected as (

    select
        u.*,
        -- How many days of its own sales a series needs before they outweigh the usual rate. An
        -- item that sells every day needs few, one that sells twice a year needs many.
        least(greatest(6 / u.usual_rate, 10), 120) as trust_days,
        least(greatest(coalesce(q.quarter_index, 1), 0.05), 5) as quarter_index
    from usual as u
    left join quarter as q using (as_of, category_id)

),

-- Units per day in an average week, from a year and from a quarter of the series' own sales.
year_levels as (

    select
        *,
        (units_52w + trust_days * usual_rate) / (available_days_52w + trust_days) as year_level
    from expected

),

levels as (

    select
        *,
        (units_13w / quarter_index + trust_days * year_level) / (available_days_13w + trust_days)
            as quarter_level
    from year_levels

),

weeks as (

    select
        l.*,
        h.horizon_week,
        cast(l.as_of + cast(7 * (h.horizon_week - 1) as integer) as date) as week_start
    from levels as l
    cross join horizons as h

),

in_season as (

    select
        w.*,
        least(greatest(coalesce(s.week_index, 1), 0.05), 6) as season_index
    from weeks as w
    left join season as s
        on
            w.as_of = s.as_of and w.category_id = s.category_id
            and s.week_start = w.week_start - 364

)

select
    w.as_of,
    w.location_id,
    w.item_id,
    w.category_id,
    cast(w.horizon_week as integer) as horizon_week,
    w.week_start,
    -- The planner's rule: the usual level, with more of the last quarter in it for the near weeks,
    -- times how the category did in the same week last year.
    7 * w.season_index * exp(
        if(w.horizon_week <= 8, 0.7, 0.4) * ln(w.quarter_level)
        + if(w.horizon_week <= 8, 0.3, 0.6) * ln(w.year_level)
    ) as rule_units,
    w.season_index,
    coalesce(p.promotion_days, 0) as promotion_days,
    -- The discount spread over the week: 20% for all seven days is 1.4.
    coalesce(p.promotion_days * cast(p.planned_discount_percent as double) / 100, 0)
        as promotion_strength,
    cast(w.list_price_uah as double) as list_price_uah,
    w.days_listed
from in_season as w
left join promotion_plan as p
    on w.as_of = p.as_of and w.item_id = p.item_id and w.week_start = p.week_start
where p.promotion_days > 0 or not $only_promoted
order by w.as_of, w.location_id, w.item_id, w.horizon_week
