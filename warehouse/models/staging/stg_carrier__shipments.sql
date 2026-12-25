-- What the carrier last said about each shipment to the warehouse, and how often it moved the date.
with updates as (

    select
        shipment_id,
        {{ code('purchase_order') }} as purchase_order,
        {{ code('item_code') }} as item_id,
        units,
        status,
        eta,
        updated_at,
        _night,
        lag(eta) over (partition by shipment_id order by _night, updated_at) as previous_eta,
        row_number() over (partition by shipment_id order by _night desc, updated_at desc)
            as updates_after
    from {{ source('carrier', 'shipments') }}

),

counted as (

    select
        *,
        sum(case when eta <> previous_eta then 1 else 0 end) over (partition by shipment_id)
            as eta_changes
    from updates

)

select
    shipment_id,
    purchase_order,
    item_id,
    units,
    status,
    eta,
    {{ pieces('eta_changes') }} as eta_changes,
    _night as last_updated_night
from counted
where updates_after = 1
