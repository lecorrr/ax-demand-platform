{{ config(group='demand_data', meta={'runbook': 'assortment-vanished', 'dagster': {'ref': {'name': 'int_listings'}}}) }}
-- AX writes its assortment tables anew when assortments are processed. Read in the middle of that they
-- are empty or half full, and whatever is missing would get no features and no forecast. Goods that
-- leave by their last day are not missing: the night before knew that day too.
with nights as (

    select
        max(_night) as last_night,
        max(case when nights_after = 2 then _night end) as night_before
    from (
        select _night, row_number() over (order by _night desc) as nights_after
        from {{ source('ax', 'landed_tables') }}
        where table_name = 'RETAILASSORTMENTLOOKUP'
    ) as landings

),

listed as (

    select
        listings.location_id,
        listings.item_id,
        max(case when {{ known_on('nights.night_before', 'listings') }} then 1 else 0 end)
            as was_listed,
        max(case when {{ known_on('nights.last_night', 'listings') }} then 1 else 0 end) as is_listed
    from {{ ref('int_listings') }} as listings
    inner join nights
        on nights.last_night between listings.listed_from and listings.listed_to
    where not listings.is_exclusion
    group by 1, 2

)

select listed_before, vanished
from (
    select
        sum(was_listed) as listed_before,
        sum(case when was_listed = 1 and is_listed = 0 then 1 else 0 end) as vanished
    from listed
) as compared
-- One in ten is more than any store that closes, or any category that is given up.
where vanished > 0.1 * listed_before
