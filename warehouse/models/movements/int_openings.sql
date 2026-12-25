-- When each store opened, as each night knew it: the first day that its tills told of while there were
-- goods in it. Tills are tried out for weeks before a store opens, and one receipt of that time would
-- make every item in its assortment look sold out until it does.
with received as (

    select
        location_id,
        known_from,
        min(min(stock_day)) over (
            partition by location_id order by known_from rows unbounded preceding
        ) as first_day
    from {{ ref('stg_ax__stock_transactions') }}
    where is_physical and units > 0
    group by location_id, known_from

),

goods as (

    select
        location_id,
        first_day,
        min(known_from) as known_from,
        coalesce(
            lead(min(known_from)) over (partition by location_id order by min(known_from)), {{ forever() }}
        ) as known_to
    from received
    group by location_id, first_day

),

told as (

    -- A day that is told of late can move the opening back, and so can goods that are posted late.
    select
        goods.location_id,
        goods.known_from as goods_known_from,
        greatest(reports.reported_on, goods.known_from) as known_from,
        min(reports.business_day) as first_day
    from goods
    inner join {{ ref('int_reported_store_days') }} as reports
        on goods.location_id = reports.location_id
        and goods.first_day <= reports.business_day
        and goods.known_to > reports.reported_on
    group by 1, 2, 3

),

openings as (

    select
        location_id,
        known_from,
        min(first_day) over (
            partition by location_id, goods_known_from order by known_from rows unbounded preceding
        ) as opened_on
    from told

),

compared as (

    select
        *,
        lag(opened_on) over (partition by location_id order by known_from) as opened_before
    from openings

)

select
    location_id,
    opened_on,
    known_from,
    coalesce(lead(known_from) over (partition by location_id order by known_from), {{ forever() }})
        as known_to
from compared
where opened_on is distinct from opened_before
