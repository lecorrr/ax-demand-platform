-- The inventory ledger: goods that moved, and goods that are expected or promised.
with versions as (

    {{ row_versions(
        'INVENTTRANS',
        [
            'INVENTTRANSORIGIN', 'ITEMID', 'INVENTDIMID', 'QTY', 'STATUSISSUE', 'STATUSRECEIPT',
            'DATEPHYSICAL', 'DATEFINANCIAL', 'DATEINVENT', 'DATEEXPECTED'
        ],
        first_known=ledger_first_known(),
        kept_when='STATUSISSUE = 1 or STATUSRECEIPT = 1'
    ) }}

),

transactions as (

    -- Goods can be registered in the store before their papers are posted: they are there from then.
    {{ with_believed_days(
        'versions', 'coalesce(' ~ ax_date('DATEINVENT') ~ ', ' ~ ax_date('DATEPHYSICAL') ~ ')'
    ) }}

),

origins as (

    {{ last_versions('INVENTTRANSORIGIN', ['INVENTTRANSID', 'REFERENCECATEGORY', 'REFERENCEID']) }}

)

select
    transactions.rec_id as transaction_id,
    {{ code('transactions.ITEMID') }} as item_id,
    {{ code('transactions.INVENTDIMID') }} as place_id,
    places.location_id,
    coalesce(places.is_for_sale, false) as is_for_sale,
    types.movement_type,
    origins.REFERENCECATEGORY as movement_code,
    {{ code('origins.REFERENCEID') }} as document_id,
    {{ code('origins.INVENTTRANSID') }} as lot_id,
    -- Goods that left on a sales order. What is posted on the same lot later belongs to that sale,
    -- so the reversal of a posting made twice does not look like goods a customer brought back. The
    -- first row of a lot decides, and it never changes.
    coalesce(types.movement_type = 'sales order', false)
    and first_value(transactions.QTY) over (
        partition by transactions.INVENTTRANSORIGIN
        order by transactions.known_from, transactions.rec_id
    ) < 0 as is_sale,
    {{ pieces('transactions.QTY') }} as units,
    statuses.status,
    coalesce(statuses.is_physical, false) as is_physical,
    case when statuses.is_physical then transactions.believed_day end as stock_day,
    transactions.stated_on,
    {{ ax_date('transactions.DATEEXPECTED') }} as expected_on,
    transactions.known_from,
    transactions.known_to,
    transactions.gone_since
from transactions
left join origins
    on transactions.INVENTTRANSORIGIN = origins.rec_id
left join {{ ref('stg_ax__places') }} as places
    on {{ code('transactions.INVENTDIMID') }} = places.place_id
left join {{ ref('movement_types') }} as types
    on origins.REFERENCECATEGORY = types.code
left join {{ ref('stock_statuses') }} as statuses
    on statuses.side = case when transactions.STATUSISSUE > 0 then 'issue' else 'receipt' end
    and statuses.code = transactions.STATUSISSUE + transactions.STATUSRECEIPT
where {{ is_goods('transactions.ITEMID') }}
