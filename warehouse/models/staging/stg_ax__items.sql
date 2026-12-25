-- Goods, and the buyer group each belongs to.
select
    {{ code('ITEMID') }} as item_id,
    NAMEALIAS as item_name,
    {{ code('ITEMBUYERGROUPID') }} as category_id,
    PRODUCT as product_id,
    known_from,
    known_to
from (
    {{ row_versions('INVENTTABLE', ['ITEMID', 'NAMEALIAS', 'ITEMBUYERGROUPID', 'ITEMTYPE', 'PRODUCT']) }}
) as versions
-- 2 is a service. What an upgraded AX still calls a bill of materials has stock like any item.
where ITEMTYPE <> 2
