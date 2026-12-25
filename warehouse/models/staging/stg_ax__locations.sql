-- Places with a stock of their own: stores, warehouses, and goods on the road between them. As AX last
-- told of them: a store that has closed for good may be deleted there, and what it sold stays sold.
with warehouses as (

    {{ last_versions(
        'INVENTLOCATION', ['INVENTLOCATIONID', 'NAME', 'INVENTLOCATIONTYPE'],
        key=code('INVENTLOCATIONID')
    ) }}

),

stores as (

    {{ last_versions(
        'RETAILCHANNELTABLE', ['STORENUMBER', 'INVENTLOCATION', 'CHANNELTYPE', 'OMOPERATINGUNITID'],
        key=code('STORENUMBER')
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
