-- What was known about each listed series on the morning of a snapshot. Published for data science.
{%- set windows = [1, 4, 13, 52] %}
with known_listings as (

    select
        nights.as_of,
        nights.is_recorded,
        listings.location_id,
        listings.item_id,
        listings.is_exclusion,
        listings.listed_from,
        listings.listed_to,
        max(listings.listed_to) over (
            partition by
                nights.as_of, listings.location_id, listings.item_id, listings.is_exclusion
            order by listings.listed_from, listings.listed_to
            rows between unbounded preceding and 1 preceding
        ) as listed_until
    from {{ ref('int_nights') }} as nights
    inner join {{ ref('int_listings') }} as listings
        on {{ known_on('nights.as_of', 'listings') }}
        and listings.listed_from <= nights.as_of
    where nights.purpose = 'snapshot'

),

listed as (

    -- Listed since the last gap. One assortment often takes over from another.
    select
        as_of,
        is_recorded,
        location_id,
        item_id,
        max(
            case
                when is_exclusion then null
                when listed_until is null then listed_from
                when {{ days_between('listed_until', 'listed_from') }} > 1 then listed_from
            end
        ) as listed_from
    from known_listings
    group by 1, 2, 3, 4
    having
        max(case when not is_exclusion and listed_to >= as_of then 1 else 0 end) = 1
        and max(case when is_exclusion and listed_to >= as_of then 1 else 0 end) = 0

),

series_windows as (

    select
        as_of,
        location_id,
        item_id,
        {% for weeks in windows %}
        {%- set first_day = add_days('as_of', -7 * weeks) %}
        sum(case when business_day >= {{ first_day }} then units_sold else 0 end)
            as units_{{ weeks }}w,
        sum(case when business_day >= {{ first_day }} then available_days else 0 end)
            as available_days_{{ weeks }}w,
        {% endfor %}
        sum(
            case
                when availability = 'not_reported' and business_day >= {{ add_days('as_of', -7) }}
                    then 1
                else 0
            end
        ) as unreported_days_1w,
        max(case when business_day = {{ add_days('as_of', -1) }} then closing_units end)
            as stock_units
    from {{ ref('int_known_days') }}
    group by 1, 2, 3

),

item_windows as (

    select
        as_of,
        item_id,
        {% for weeks in [4, 52] %}
        sum(units_{{ weeks }}w) as units_{{ weeks }}w,
        sum(available_days_{{ weeks }}w) as available_days_{{ weeks }}w,
        {% endfor %}
    from series_windows
    group by 1, 2

),

promoted as (

    -- How much of the recent sales was made at a lower price. A day counts once, however many offers
    -- it had.
    select
        nights.as_of,
        promotions.item_id,
        count(distinct calendar.day) as promotion_days_4w
    from {{ ref('int_nights') }} as nights
    inner join {{ ref('stg_ax__promotions') }} as promotions
        on {{ known_on('nights.as_of', 'promotions') }}
        and promotions.first_day < nights.as_of
        and promotions.last_day >= {{ add_days('nights.as_of', -28) }}
    inner join (
        {{ all_days(
            "(select " ~ add_days('min(as_of)', -28) ~ " from " ~ ref('int_nights') ~ ")",
            "(select max(as_of) from " ~ ref('int_nights') ~ ")"
        ) }}
    ) as calendar
        on calendar.day between promotions.first_day and promotions.last_day
        and calendar.day >= {{ add_days('nights.as_of', -28) }}
        and calendar.day < nights.as_of
    where nights.purpose = 'snapshot'
    group by 1, 2

),

list_prices as (

    -- An old agreement that nobody closed is still valid. Of several prices AX takes the lowest.
    select nights.as_of, prices.item_id, min(prices.list_price_uah) as list_price_uah
    from {{ ref('int_nights') }} as nights
    inner join {{ ref('stg_ax__prices') }} as prices
        on {{ known_on('nights.as_of', 'prices') }}
        and nights.as_of between prices.valid_from and prices.valid_to
    where nights.purpose = 'snapshot'
    group by 1, 2

)

select
    listed.as_of,
    listed.location_id,
    listed.item_id,
    items.category_id,
    listed.is_recorded,
    {{ days_between('listed.listed_from', 'listed.as_of') }} as days_listed,
    {% for weeks in windows %}
    {{ pieces('coalesce(series_windows.units_' ~ weeks ~ 'w, 0)') }} as units_{{ weeks }}w,
    {{ pieces('coalesce(series_windows.available_days_' ~ weeks ~ 'w, 0)') }}
        as available_days_{{ weeks }}w,
    {% endfor %}
    {{ pieces('coalesce(series_windows.unreported_days_1w, 0)') }} as unreported_days_1w,
    {% for weeks in [4, 52] %}
    {{ pieces('coalesce(item_windows.units_' ~ weeks ~ 'w, 0)') }} as item_units_{{ weeks }}w,
    {{ pieces('coalesce(item_windows.available_days_' ~ weeks ~ 'w, 0)') }}
        as item_available_days_{{ weeks }}w,
    {% endfor %}
    {{ pieces('coalesce(promoted.promotion_days_4w, 0)') }} as promotion_days_4w,
    {{ pieces('coalesce(series_windows.stock_units, 0)') }} as stock_units,
    list_prices.list_price_uah
from listed
-- In the category it was in then. Items move to another one every season.
inner join {{ ref('stg_ax__items') }} as items
    on listed.item_id = items.item_id
    and {{ known_on('listed.as_of', 'items') }}
left join series_windows
    on listed.as_of = series_windows.as_of
    and listed.location_id = series_windows.location_id
    and listed.item_id = series_windows.item_id
left join item_windows
    on listed.as_of = item_windows.as_of
    and listed.item_id = item_windows.item_id
left join promoted
    on listed.as_of = promoted.as_of
    and listed.item_id = promoted.item_id
left join list_prices
    on listed.as_of = list_prices.as_of
    and listed.item_id = list_prices.item_id
