-- Deliveries to the warehouse, one row per purchase order line: when the supplier promised it, when
-- the carrier expects it and when it came. AX knows the promise, only the carrier knows of delays.
with shipments as (

    -- A line can come in several shipments, and is there when the last of them is.
    select
        purchase_order,
        item_id,
        max(eta) as eta,
        {{ pieces('sum(eta_changes)') }} as eta_changes
    from {{ ref('stg_carrier__shipments') }}
    where units > 0
    group by 1, 2

)

select
    purchases.transaction_id as purchase_line_id,
    purchases.document_id as purchase_order,
    purchases.location_id,
    purchases.item_id,
    purchases.units as units_ordered,
    purchases.expected_on as promised_on,
    shipments.eta as carrier_eta,
    coalesce(shipments.eta, purchases.expected_on) as expected_on,
    coalesce(shipments.eta_changes, 0) as eta_changes,
    case when purchases.is_physical then purchases.stock_day end as received_on,
    {{ days_between(
        'purchases.expected_on',
        'case when purchases.is_physical then purchases.stock_day else coalesce(shipments.eta, purchases.expected_on) end'
    ) }} as days_late
from {{ ref('stg_ax__stock_transactions') }} as purchases
left join shipments
    on purchases.document_id = shipments.purchase_order
    and purchases.item_id = shipments.item_id
where
    purchases.movement_type = 'purchase'
    -- What goes back to a supplier is in the ledger as a purchase too, with a minus.
    and purchases.units > 0
    and {{ is_current('purchases') }}
