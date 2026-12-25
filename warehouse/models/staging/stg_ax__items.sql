-- Goods, and the buyer group each belongs to.
with versions as (

    select
        *,
        -- What was sold of an item stays sold when AX deletes the item, so it is remembered as it was.
        coalesce(
            lead(known_from) over (partition by {{ code('ITEMID') }} order by known_from), {{ forever() }}
        ) as remembered_to
    from (
        {{ row_versions(
            'INVENTTABLE', ['ITEMID', 'NAMEALIAS', 'ITEMBUYERGROUPID', 'ITEMTYPE', 'PRODUCT']
        ) }}
    ) as items

)

select
    {{ code('ITEMID') }} as item_id,
    NAMEALIAS as item_name,
    {{ code('ITEMBUYERGROUPID') }} as category_id,
    PRODUCT as product_id,
    known_from,
    known_to,
    remembered_to
from versions
-- 2 is a service. What an upgraded AX still calls a bill of materials has stock like any item.
where ITEMTYPE <> 2
