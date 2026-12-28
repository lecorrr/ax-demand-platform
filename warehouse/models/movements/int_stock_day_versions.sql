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
with in_time as (

    -- Units and listings change all days after them as well, and a late change is in time for those
    -- that had not been known yet.
    select
        location_id,
        item_id,
        greatest(business_day, {{ add_days('night', -1) }}) as known_day,
        units,
        listings,
        case when is_late then 0 else units end as net_units,
        case when is_late then 0 else units_in end as units_in,
        case when is_late then 0 else units_sold end as units_sold
    from {{ ref('int_stock_changes') }}
    union all
    -- What came late may be of a day before all of these, and that day has a first version too.
    select location_id, item_id, min(business_day), 0, 0, 0, 0, 0
    from {{ ref('int_stock_changes') }}
    group by location_id, item_id

),

spans as (

    -- What was there holds until the next day that something changed in time.
    select
        location_id,
        item_id,
        known_day,
        coalesce(
            {{ add_days('lead(known_day) over history', -1) }},
            {{ add_days(last_night, -1) }}
        ) as last_day,
        sum(sum(units)) over history as closing_units,
        sum(sum(listings)) over history as listings,
        sum(net_units) as net_units,
        sum(units_in) as units_in,
        sum(units_sold) as units_sold
    from in_time
    group by location_id, item_id, known_day
    window history as (partition by location_id, item_id order by known_day)

),

first_versions as (

    -- Every day as the night after it knew it.
    select
        spans.location_id,
        spans.item_id,
        spans.day as business_day,
        {{ add_days('spans.day', 1) }} as known_from,
        spans.closing_units,
        spans.listings,
        case when spans.day = spans.known_day then spans.net_units else 0 end as net_units,
        case when spans.day = spans.known_day then spans.units_in else 0 end as units_in,
        case when spans.day = spans.known_day then spans.units_sold else 0 end as units_sold,
        reports.reported_on
    from ({{ every_day_of('spans', 'known_day', 'last_day') }}) as spans
    left join {{ ref('int_reported_store_days') }} as reports
        on spans.location_id = reports.location_id
        and spans.day = reports.business_day

),

late as (

    -- What moves neither units nor listings is news of its own day only.
    select
        *,
        case
            when units <> 0 or listings <> 0 then {{ add_days('night', -2) }} else business_day
        end as last_day
    from {{ ref('int_stock_changes') }}
    where is_late

),

later_changes as (

    select
        location_id,
        item_id,
        day as business_day,
        night as known_from,
        units as closing_units,
        listings,
        case when day = business_day then units else 0 end as net_units,
        case when day = business_day then units_in else 0 end as units_in,
        case when day = business_day then units_sold else 0 end as units_sold,
        cast(null as date) as reported_on
    from ({{ every_day_of('late', 'business_day', 'last_day') }}) as late
    union all
    select location_id, item_id, business_day, reported_on, 0, 0, 0, 0, 0, reported_on
    from first_versions
    where reported_on > known_from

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
        max(max(reported_on)) over history as reported_on,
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
        locations.location_kind <> 'store'
        or coalesce(versions.reported_on <= versions.known_from, false) as is_reported,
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
