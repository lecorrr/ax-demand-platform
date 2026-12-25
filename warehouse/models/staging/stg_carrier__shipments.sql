-- What the carrier last said about each shipment to the warehouse, and how often it moved the date.
with updates as (

    select
        shipment_id,
        {{ code('purchase_order') }} as purchase_order,
        {{ code('item_code') }} as item_id,
        units,
        status,
        eta as stated_eta,
        -- A date a year away from the message is a slip, or stands for one that is not known.
        case
            when abs({{ days_between('cast(updated_at as date)', 'eta') }}) <= 366 then eta
        end as eta,
        updated_at,
        _night,
        row_number() over (partition by shipment_id order by _night desc, updated_at desc)
            as updates_after
    from {{ source('carrier', 'shipments') }}

),

compared as (

    select
        *,
        lag(eta) over (partition by shipment_id order by _night, updated_at) as previous_eta
    from updates

),

counted as (

    select
        *,
        sum(case when eta <> previous_eta then 1 else 0 end) over (partition by shipment_id)
            as eta_changes
    from compared

)

select
    shipment_id,
    purchase_order,
    item_id,
    units,
    status,
    stated_eta,
    eta,
    {{ pieces('eta_changes') }} as eta_changes,
    _night as last_updated_night
from counted
where updates_after = 1
