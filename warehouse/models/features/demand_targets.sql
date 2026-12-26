-- What each listed series sold in each full week, and on how many days it could be bought. These are
-- the numbers a forecast is trained on and compared with.
--
-- `settled_on` is the night since which the week has been known as it is now. A backtest that pretends
-- to live on night N may use only weeks settled by N.
{%- set last_night -%}
(select as_of from {{ ref('int_nights') }} where purpose = 'last night')
{%- endset %}
with learnt as (

    -- A version of a day counts from the night that brought it, and is taken back by the night that
    -- knew better. The sum over the nights up to N is the week as N knew it.
    {% for night, sign in [('known_from', 1), ('known_to', -1)] %}
    select
        location_id,
        item_id,
        {{ week_start('business_day') }} as week_start,
        {{ night }} as night,
        {{ sign }} as listed_days,
        case when availability in ('in_stock', 'sold_out') then {{ sign }} else 0 end as available_days,
        case when availability = 'sold_out' then {{ sign }} else 0 end as sold_out_days,
        case when availability = 'not_reported' then {{ sign }} else 0 end as unreported_days,
        {{ sign }} * units_sold as units_sold
    from {{ ref('int_stock_day_versions') }}
    where is_listed and {{ night }} <= {{ last_night }}
    {% if not loop.last %}union all{% endif %}
    {% endfor %}

),

changes as (

    -- By night, because most of what is learnt later changes nothing here: the same assortment under
    -- another number, or one unit less of many. Nobody asks for a week before it is over.
    select
        location_id,
        item_id,
        week_start,
        greatest(night, {{ add_days('week_start', 7) }}) as changed_on,
        sum(listed_days) as listed_days,
        sum(available_days) as available_days,
        sum(sold_out_days) as sold_out_days,
        sum(unreported_days) as unreported_days,
        sum(units_sold) as units_sold
    from learnt
    -- The week that has not ended yet is left out.
    where {{ add_days('week_start', 7) }} <= {{ last_night }}
    group by 1, 2, 3, 4

)

select
    location_id,
    item_id,
    week_start,
    {{ pieces('sum(listed_days)') }} as listed_days,
    {{ pieces('sum(available_days)') }} as available_days,
    {{ pieces('sum(sold_out_days)') }} as sold_out_days,
    {{ pieces('sum(unreported_days)') }} as unreported_days,
    {{ pieces('sum(units_sold)') }} as weekly_units_sold,
    max(
        case
            when
                listed_days <> 0 or available_days <> 0 or sold_out_days <> 0
                or unreported_days <> 0 or units_sold <> 0
                then changed_on
        end
    ) as settled_on
from changes
group by 1, 2, 3
-- By its full name the column that is summed, and not the sum: BigQuery would take that one.
having sum(changes.listed_days) > 0
