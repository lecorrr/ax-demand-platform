-- Where goods can be, under the dimension number that the ledger refers to: a location and a bin in
-- it. A location has many of these numbers, since AX makes one for every serial number, colour and
-- batch as well. It never changes a combination, so there are no versions here. One that AX has
-- cleaned up still says where old goods were.
select
    {{ code('dimensions.INVENTDIMID') }} as place_id,
    locations.location_id,
    {{ code('dimensions.WMSLOCATIONID') }} as bin,
    coalesce(locations.location_kind in ('store', 'warehouse'), false)
    and {{ code('dimensions.WMSLOCATIONID') }} not in (
        {%- for bin in var('bins_not_for_sale') %}'{{ bin }}'{{ ', ' if not loop.last }}{% endfor -%}
    ) as is_for_sale
from (
    {{ last_versions(
        'INVENTDIM', ['INVENTDIMID', 'INVENTLOCATIONID', 'WMSLOCATIONID'], key=code('INVENTDIMID')
    ) }}
) as dimensions
left join {{ ref('stg_ax__locations') }} as locations
    on {{ code('dimensions.INVENTLOCATIONID') }} = locations.location_id
