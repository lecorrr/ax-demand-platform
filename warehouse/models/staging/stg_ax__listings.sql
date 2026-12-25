-- Which store should carry which item, from when to when, as each night knew it. An assortment names
-- products, and a store carries assortments. `listed_from` is empty for what has no first day and was
-- there before anybody watched.
with lines as (

    select
        *,
        -- AX can write its rows anew under other numbers, so a line is known by what it says.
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
        lines.rec_id as line_id,
        carried.rec_id as carried_id,
        locations.location_id,
        items.item_id,
        -- 1 takes a product out of what the store's assortments include.
        lines.LINETYPE = 1 as is_exclusion,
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

),

followed as (

    select
        *,
        lead(known_from) over (partition by line_id, carried_id order by known_from) as next_known_from
    from known

)

select
    location_id,
    item_id,
    is_exclusion,
    listed_from,
    listed_to,
    known_from,
    known_to
from known
union all
-- What AX no longer says ended on the day before the night that missed it. Otherwise the next season's
-- assortment, which replaces this one, would take a year of history away with it.
select
    location_id,
    item_id,
    is_exclusion,
    listed_from,
    least(listed_to, {{ add_days('known_to', -1) }}) as listed_to,
    known_to as known_from,
    {{ forever() }} as known_to
from followed
where known_to < {{ forever() }} and next_known_from is distinct from known_to
