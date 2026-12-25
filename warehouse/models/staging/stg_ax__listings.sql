-- Which store should carry which item, from when to when, as each night knew it. An assortment
-- names products, and a store carries assortments.
with lines as (

    {{ row_versions(
        'RETAILASSORTMENTLOOKUP', ['ASSORTMENTID', 'PRODUCTID', 'LINETYPE', 'VALIDFROM', 'VALIDTO']
    ) }}

),

carried as (

    {{ row_versions('RETAILASSORTMENTLOOKUPCHANNELGROUP', ['ASSORTMENTID', 'OMOPERATINGUNITID']) }}

)

select
    places.location_id,
    items.item_id,
    cast(lines.VALIDFROM as date) as listed_from,
    cast(lines.VALIDTO as date) as listed_to,
    greatest(lines.known_from, carried.known_from, items.known_from) as known_from,
    least(lines.known_to, carried.known_to, items.known_to) as known_to
from lines
inner join carried
    on lines.ASSORTMENTID = carried.ASSORTMENTID
    and {{ known_together('lines', 'carried') }}
inner join {{ ref('stg_ax__places') }} as places
    on carried.OMOPERATINGUNITID = places.operating_unit_id
    and places.bin = ''
inner join {{ ref('stg_ax__items') }} as items
    on lines.PRODUCTID = items.product_id
    and {{ known_together('lines', 'items') }}
    and {{ known_together('carried', 'items') }}
-- 1 takes a product out of an assortment that would otherwise include it.
where lines.LINETYPE = 0
