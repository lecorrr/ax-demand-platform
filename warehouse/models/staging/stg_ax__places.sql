-- Where stock can be: a warehouse of AX and a bin in it, under the dimension number that the ledger
-- refers to. AX never changes a combination of dimensions, so there are no versions here.
with dimensions as (

    {{ row_versions('INVENTDIM', ['INVENTDIMID', 'INVENTLOCATIONID', 'WMSLOCATIONID']) }}

),

warehouses as (

    {{ row_versions('INVENTLOCATION', ['INVENTLOCATIONID', 'NAME', 'INVENTLOCATIONTYPE']) }}

),

stores as (

    {{ row_versions(
        'RETAILCHANNELTABLE', ['STORENUMBER', 'INVENTLOCATION', 'CHANNELTYPE', 'OMOPERATINGUNITID']
    ) }}

)

select
    dimensions.INVENTDIMID as place_id,
    {{ code('dimensions.INVENTLOCATIONID') }} as location_id,
    {{ code('dimensions.WMSLOCATIONID') }} as bin,
    warehouses.NAME as location_name,
    {{ code('stores.STORENUMBER') }} as store_number,
    stores.OMOPERATINGUNITID as operating_unit_id,
    case
        when stores.rec_id is not null then 'store'
        when warehouses.INVENTLOCATIONTYPE = 2 then 'transit'
        else 'warehouse'
    end as location_kind,
    coalesce(warehouses.INVENTLOCATIONTYPE <> 2, false)
    and {{ code('dimensions.WMSLOCATIONID') }} not in (
        {%- for bin in var('bins_not_for_sale') %}'{{ bin }}'{{ ', ' if not loop.last }}{% endfor -%}
    ) as is_for_sale
from dimensions
left join warehouses
    on {{ code('dimensions.INVENTLOCATIONID') }} = {{ code('warehouses.INVENTLOCATIONID') }}
    and {{ is_current('warehouses') }}
left join stores
    on {{ code('dimensions.INVENTLOCATIONID') }} = {{ code('stores.INVENTLOCATION') }}
    -- A store with tills (0). A web store names a warehouse that is not its own.
    and stores.CHANNELTYPE = 0
    and {{ is_current('stores') }}
where {{ is_current('dimensions') }}
