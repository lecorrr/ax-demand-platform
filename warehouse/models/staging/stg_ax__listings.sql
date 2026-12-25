-- Which store should carry which item, from when to when, as each night knew it. An assortment names
-- products, and a store carries assortments. `listed_from` is empty for what has no first day and was
-- there before anybody watched.
with lines as (

    select
        *,
        {{ first_appeared('ASSORTMENTID, PRODUCTID, LINETYPE') }} as appeared_on
    from (
        {{ row_versions(
            'RETAILASSORTMENTLOOKUP', ['ASSORTMENTID', 'PRODUCTID', 'LINETYPE', 'VALIDFROM', 'VALIDTO']
        ) }}
    ) as versions

),

carried as (

    select
        *,
        {{ first_appeared('ASSORTMENTID, OMOPERATINGUNITID') }} as appeared_on
    from (
        {{ row_versions('RETAILASSORTMENTLOOKUPCHANNELGROUP', ['ASSORTMENTID', 'OMOPERATINGUNITID']) }}
    ) as versions

),

known as (

    select
        locations.location_id,
        items.item_id,
        case
            when carried.appeared_on is null
                then coalesce({{ ax_date('lines.VALIDFROM') }}, lines.appeared_on)
            -- The store took on an assortment that others had carried for longer.
            else greatest(
                coalesce({{ ax_date('lines.VALIDFROM') }}, carried.appeared_on), carried.appeared_on
            )
        end as listed_from,
        coalesce({{ ax_date('lines.VALIDTO') }}, {{ forever() }}) as listed_to,
        greatest(lines.known_from, carried.known_from, items.known_from) as known_from,
        least(lines.known_to, carried.known_to, items.known_to) as known_to
    from lines
    inner join carried
        on lines.ASSORTMENTID = carried.ASSORTMENTID
        and {{ known_together('lines', 'carried') }}
    inner join {{ ref('stg_ax__locations') }} as locations
        on carried.OMOPERATINGUNITID = locations.operating_unit_id
    inner join {{ ref('stg_ax__items') }} as items
        on lines.PRODUCTID = items.product_id
        and {{ known_together('lines', 'items') }}
        and {{ known_together('carried', 'items') }}
    where lines.LINETYPE = 0

)

select
    location_id,
    item_id,
    listed_from,
    listed_to,
    known_from,
    known_to
from known
