{{ config(
    severity='warn',
    meta={'runbook': 'unusual-volume', 'dagster': {'ref': {'name': 'fct_sales_daily'}}}
) }}
-- Yesterday's units per reporting store against the same weekday of the four weeks before. A half
-- landed table or a price mistake shows here first; so does Black Friday, which is fine.
with daily as (

    select
        store_days.business_day,
        sum(coalesce(sales.units_sold, 0)) / count(distinct store_days.location_id) as units_per_store
    from {{ ref('fct_store_day') }} as store_days
    left join {{ ref('fct_sales_daily') }} as sales
        on store_days.location_id = sales.location_id
        and store_days.business_day = sales.business_day
    where store_days.is_reported
    group by 1

),

yesterday as (

    select max(business_day) as business_day from daily

),

usual as (

    select avg(daily.units_per_store) as units_per_store
    from daily
    cross join yesterday
    where
        daily.business_day in (
            {% for weeks in [1, 2, 3, 4] -%}
            {{ add_days('yesterday.business_day', -7 * weeks) }}{{ ', ' if not loop.last }}
            {%- endfor %}
        )

)

select
    daily.business_day,
    daily.units_per_store,
    usual.units_per_store as usual_units_per_store
from daily
inner join yesterday
    on daily.business_day = yesterday.business_day
cross join usual
where
    daily.units_per_store < 0.4 * usual.units_per_store
    or daily.units_per_store > 2.5 * usual.units_per_store
