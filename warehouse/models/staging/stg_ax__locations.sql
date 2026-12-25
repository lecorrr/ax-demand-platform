-- Places with a stock of their own: stores, warehouses, and goods on the road between them.
with warehouses as (

    {{ row_versions('INVENTLOCATION', ['INVENTLOCATIONID', 'NAME', 'INVENTLOCATIONTYPE']) }}

),

stores as (

    {{ row_versions(
        'RETAILCHANNELTABLE', ['STORENUMBER', 'INVENTLOCATION', 'CHANNELTYPE', 'OMOPERATINGUNITID']
    ) }}

)

select
    {{ code('warehouses.INVENTLOCATIONID') }} as location_id,
    warehouses.NAME as location_name,
    case
        when stores.rec_id is not null then 'store'
        when warehouses.INVENTLOCATIONTYPE = 1 then 'quarantine'
        when warehouses.INVENTLOCATIONTYPE = 2 then 'transit'
        else 'warehouse'
    end as location_kind,
    {{ code('stores.STORENUMBER') }} as store_number,
    stores.OMOPERATINGUNITID as operating_unit_id
from warehouses
left join stores
    on {{ code('warehouses.INVENTLOCATIONID') }} = {{ code('stores.INVENTLOCATION') }}
    -- A store with tills (0). A web store names a warehouse that is not its own.
    and stores.CHANNELTYPE = 0
    and {{ is_current('stores') }}
where {{ is_current('warehouses') }}
