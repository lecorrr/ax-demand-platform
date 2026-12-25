-- AX's own balance of what is physically there, per item and place, as last landed.
select
    {{ code('ITEMID') }} as item_id,
    {{ code('versions.INVENTDIMID') }} as place_id,
    places.location_id,
    coalesce(places.is_for_sale, false) as is_for_sale,
    {{ pieces('PHYSICALINVENT') }} as physical_units
from ({{ row_versions('INVENTSUM', ['ITEMID', 'INVENTDIMID', 'PHYSICALINVENT']) }}) as versions
left join {{ ref('stg_ax__places') }} as places
    on {{ code('versions.INVENTDIMID') }} = places.place_id
where {{ is_current('versions') }} and {{ is_goods('versions.ITEMID') }}
