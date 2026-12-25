{{ config(
    severity='warn',
    meta={'runbook': 'unknown-shipment', 'dagster': {'ref': {'name': 'stg_carrier__shipments'}}}
) }}
-- The carrier's date reaches an arrival by the order's number and the item. Where they do not fit, or
-- the date is no date, the arrival shows the supplier's promise as if there were no delay.
select shipment_id, purchase_order, item_id, units, status, stated_eta, last_updated_night
from {{ ref('stg_carrier__shipments') }} as shipments
where
    units > 0
    -- Two weeks are enough to ask about it.
    and last_updated_night > (
        select {{ add_days('max(last_updated_night)', -14) }} from {{ ref('stg_carrier__shipments') }}
    )
    and (
        (stated_eta is not null and eta is null)
        or not exists (
            select 1 from {{ ref('stg_ax__stock_transactions') }} as purchases
            where
                purchases.document_id = shipments.purchase_order
                and purchases.item_id = shipments.item_id
                and purchases.movement_type = 'purchase'
        )
    )
