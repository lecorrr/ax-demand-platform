-- What each night has learnt of each day of an item in a place: units that moved, came or were sold,
-- and listings that began or ended.
--
-- A night learns mostly of the day before. What it takes back of an earlier night comes with the other
-- sign.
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
        greatest(day, {{ add_days(first_day, -1) }}) as business_day,
        night,
        units,
        units_in,
        units_sold,
        listings
    from learnt

)

select
    location_id,
    item_id,
    business_day,
    night,
    -- The day had been known without it.
    night > {{ add_days('business_day', 1) }} as is_late,
    {{ pieces('sum(units)') }} as units,
    {{ pieces('sum(units_in)') }} as units_in,
    {{ pieces('sum(units_sold)') }} as units_sold,
    {{ pieces('sum(listings)') }} as listings
from dated
where night <= {{ last_night }} and business_day < {{ last_night }}
group by location_id, item_id, business_day, night
-- By its full name the column that is summed, and not the sum: BigQuery would take that one.
having
    sum(dated.units) <> 0 or sum(dated.units_in) <> 0
    or sum(dated.units_sold) <> 0 or sum(dated.listings) <> 0
