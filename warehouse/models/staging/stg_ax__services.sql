-- What is sold and never lies on a shelf: warranties, deliveries, installation. AX sells it with the
-- same receipts and orders as goods, and staging leaves those lines out.
select {{ code('ITEMID') }} as item_id
from ({{ last_versions('INVENTTABLE', ['ITEMID', 'ITEMTYPE']) }}) as items
where ITEMTYPE = 2
