-- From when to when a store carried an item, as each night knew it. AX says what a store should have. It
-- does not say that the store was not open yet, and often it gives no first day.
with first_landing as (

    select min(_night) as night from {{ source('ax', 'landed_tables') }}

),

first_goods as (

    -- As the first landing found it, and never what came to light later: features that are published
    -- must not change.
    select transactions.location_id, transactions.item_id, min(transactions.stock_day) as day
    from {{ ref('stg_ax__stock_transactions') }} as transactions
    inner join first_landing
        on {{ known_on('first_landing.night', 'transactions') }}
    where transactions.is_physical
    group by 1, 2

),

bounded as (

    select
        listings.location_id,
        listings.item_id,
        listings.is_exclusion,
        greatest(
            coalesce(
                listings.listed_from, first_goods.day, {{ add_days('first_landing.night', -1) }}
            ),
            -- A store that has told of the very first day had been open before.
            case
                when openings.opened_on > history.first_day then openings.opened_on
                else date '1900-01-01'
            end
        ) as listed_from,
        listings.listed_to,
        greatest(listings.known_from, openings.known_from) as known_from,
        least(listings.known_to, openings.known_to) as known_to
    from {{ ref('stg_ax__listings') }} as listings
    inner join {{ ref('int_openings') }} as openings
        on listings.location_id = openings.location_id
        and {{ known_together('listings', 'openings') }}
    inner join {{ ref('int_nights') }} as history
        on history.purpose = 'last night'
    cross join first_landing
    left join first_goods
        on listings.location_id = first_goods.location_id
        and listings.item_id = first_goods.item_id

)

select
    location_id,
    item_id,
    is_exclusion,
    listed_from,
    listed_to,
    known_from,
    known_to
from bounded
where listed_from <= listed_to
