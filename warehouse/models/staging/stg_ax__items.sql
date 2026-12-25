-- Items, and the buyer group each belongs to.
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
-- 0 is goods; services and bills of materials have no stock.
where ITEMTYPE = 0
