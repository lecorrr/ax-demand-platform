-- Stock, sales and availability of every item in every place on every day, as each night knew them.
-- This is the only place that says what "in stock" means.
--
-- A night learns mostly of the day before. What it learns of an earlier day, because a document was
-- dated back or a store had been offline, gives that day and those after it one more version.
{{ config(daily_table()) }}
{%- set last_night -%}
(select as_of from {{ ref('int_nights') }} where purpose = 'last night')
{%- endset %}
{%- set first_day -%}
(select first_day from {{ ref('int_nights') }} where purpose = 'last night')
{%- endset %}
{#- One exclusion outweighs any number of assortments that list the item. #}
{%- set listing = 'case when is_exclusion then -1000 else 1 end' %}
with learnt as (

    {% for night, sign in [('known_from', 1), ('known_to', -1)] %}
    select
        location_id,
        item_id,
        stock_day as day,
        {{ night }} as night,
        {{ sign }} * units as units,
        {{ sign }} * greatest(units, 0) as units_in,
        0 as units_sold,
        0 as listings
    from {{ ref('int_movement_versions') }}
    union all
    select location_id, item_id, business_day, {{ night }}, 0, 0, {{ sign }} * units_sold, 0
    from {{ ref('int_sale_versions') }}
    union all
    -- A listing is open from its first day until the day after its last.
    select location_id, item_id, listed_from, {{ night }}, 0, 0, 0, {{ sign }} * {{ listing }}
    from {{ ref('int_listings') }}
    union all
    select
        location_id,
        item_id,
        {{ add_days('least(listed_to, ' ~ last_night ~ ')', 1) }},
        {{ night }},
        0,
        0,
        0,
        {{ -sign }} * {{ listing }}
    from {{ ref('int_listings') }}
    {% if not loop.last %}union all{% endif %}
    {% endfor %}

),

dated as (

    -- What was before the first day of trade counts together, on the day before it. A chain has years
    -- of papers from that time, and nobody needs a row a day of them.
    select
        location_id,
        item_id,
        greatest(day, {{ add_days(first_day, -1) }}) as day,
        night,
        units,
        units_in,
        units_sold,
        listings
    from learnt

),

changes as (

    select
        location_id,
        item_id,
        day,
        night,
        -- The day had been known without it.
        night > {{ add_days('day', 1) }} as is_late,
        sum(units) as units,
        sum(units_in) as units_in,
        sum(units_sold) as units_sold,
        sum(listings) as listings
    from dated
    where night <= {{ last_night }} and day < {{ last_night }}
    group by location_id, item_id, day, night
    -- By its full name the column that is summed, and not the sum: BigQuery would take that one.
    having
        sum(dated.units) <> 0 or sum(dated.units_in) <> 0
        or sum(dated.units_sold) <> 0 or sum(dated.listings) <> 0

),

calendar as (

    {{ all_days(
        '(select min(day) from changes)',
        '(select ' ~ add_days('as_of', -1) ~ ' from ' ~ ref('int_nights') ~ " where purpose = 'last night')"
    ) }}

),

in_time as (

    -- Units and listings change all days after them as well, and a late change is in time for those
    -- that had not been known yet.
    select
        location_id,
        item_id,
        greatest(day, {{ add_days('night', -1) }}) as business_day,
        sum(units) as units,
        sum(listings) as listings,
        sum(case when is_late then 0 else units end) as net_units,
        sum(case when is_late then 0 else units_in end) as units_in,
        sum(case when is_late then 0 else units_sold end) as units_sold
    from changes
    group by 1, 2, 3

),

first_versions as (

    -- Every day as the night after it knew it.
    select
        series.location_id,
        series.item_id,
        calendar.day as business_day,
        {{ add_days('calendar.day', 1) }} as known_from,
        sum(coalesce(in_time.units, 0)) over history as closing_units,
        sum(coalesce(in_time.listings, 0)) over history as listings,
        coalesce(in_time.net_units, 0) as net_units,
        coalesce(in_time.units_in, 0) as units_in,
        coalesce(in_time.units_sold, 0) as units_sold,
        case when reports.reported_on <= {{ add_days('calendar.day', 1) }} then 1 else 0 end as reports
    from (
        select location_id, item_id, min(day) as first_day from changes group by location_id, item_id
    ) as series
    inner join calendar on calendar.day >= series.first_day
    left join in_time
        on series.location_id = in_time.location_id
        and series.item_id = in_time.item_id
        and calendar.day = in_time.business_day
    left join {{ ref('int_reported_store_days') }} as reports
        on series.location_id = reports.location_id
        and calendar.day = reports.business_day
    window history as (
        partition by series.location_id, series.item_id
        order by calendar.day rows unbounded preceding
    )

),

later_changes as (

    select
        changes.location_id,
        changes.item_id,
        calendar.day as business_day,
        changes.night as known_from,
        changes.units as closing_units,
        changes.listings,
        case when calendar.day = changes.day then changes.units else 0 end as net_units,
        case when calendar.day = changes.day then changes.units_in else 0 end as units_in,
        case when calendar.day = changes.day then changes.units_sold else 0 end as units_sold,
        0 as reports
    from changes
    inner join calendar
        on calendar.day >= changes.day
        and calendar.day < {{ add_days('changes.night', -1) }}
        and (calendar.day = changes.day or changes.units <> 0 or changes.listings <> 0)
    where changes.is_late
    union all
    select
        days.location_id,
        days.item_id,
        days.business_day,
        reports.reported_on,
        0,
        0,
        0,
        0,
        0,
        1
    from first_versions as days
    inner join {{ ref('int_reported_store_days') }} as reports
        on days.location_id = reports.location_id
        and days.business_day = reports.business_day
        and reports.reported_on > days.known_from

),

changed_later as (

    select distinct location_id, item_id, business_day from later_changes

),

versions as (

    select
        days.*,
        {{ forever() }} as known_to
    from first_versions as days
    where not exists (
        select 1
        from changed_later
        where
            changed_later.location_id = days.location_id
            and changed_later.item_id = days.item_id
            and changed_later.business_day = days.business_day
    )
    union all
    select
        location_id,
        item_id,
        business_day,
        known_from,
        sum(sum(closing_units)) over history as closing_units,
        sum(sum(listings)) over history as listings,
        sum(sum(net_units)) over history as net_units,
        sum(sum(units_in)) over history as units_in,
        sum(sum(units_sold)) over history as units_sold,
        sum(sum(reports)) over history as reports,
        coalesce(lead(known_from) over history, {{ forever() }}) as known_to
    from (
        select days.*
        from first_versions as days
        inner join changed_later
            on days.location_id = changed_later.location_id
            and days.item_id = changed_later.item_id
            and days.business_day = changed_later.business_day
        union all
        select * from later_changes
    ) as steps
    group by location_id, item_id, business_day, known_from
    window history as (partition by location_id, item_id, business_day order by known_from)

),

described as (

    select
        versions.location_id,
        versions.item_id,
        versions.business_day,
        versions.listings > 0 as is_listed,
        versions.closing_units - versions.net_units as opening_units,
        versions.units_in,
        versions.units_sold,
        versions.closing_units,
        locations.location_kind <> 'store' or versions.reports > 0 as is_reported,
        versions.known_from,
        versions.known_to
    from versions
    inner join {{ ref('stg_ax__locations') }} as locations
        on versions.location_id = locations.location_id

)

select
    location_id,
    item_id,
    business_day,
    is_listed,
    {{ pieces('opening_units') }} as opening_units,
    {{ pieces('units_sold') }} as units_sold,
    {{ pieces('closing_units') }} as closing_units,
    case
        -- Nothing in the morning, nothing came, nothing sold: nobody could buy it that day.
        when opening_units <= 0 and closing_units <= 0 and units_in = 0 and units_sold = 0
            then 'out_of_stock'
        when not is_reported then 'not_reported'
        when closing_units > 0 then 'in_stock'
        else 'sold_out'
    end as availability,
    known_from,
    known_to
from described
where
    -- Before the first sale there was no store to buy it in.
    business_day >= {{ first_day }}
    and (is_listed or opening_units <> 0 or closing_units <> 0 or units_sold <> 0)
