-- Till receipt lines. A line is known from the night after the tills sent it; the statement that
-- posts it later changes nothing about the sale.
select
    versions.rec_id as till_line_id,
    locations.location_id,
    {{ code('ITEMID') }} as item_id,
    cast(TRANSDATE as date) as business_day,
    -- AX writes a sale as a negative quantity and a return as a positive one.
    {{ pieces('greatest(-QTY, 0)') }} as units_sold,
    {{ pieces('greatest(QTY, 0)') }} as units_returned,
    {{ money('-NETAMOUNT') }} as net_amount_uah,
    versions.TRANSACTIONSTATUS as status_code,
    -- What nobody has explained counts, and `sales_codes_are_known` blocks until somebody does.
    coalesce(statuses.is_sale, true) as is_sale,
    nullif({{ code('versions.STATEMENTID') }}, '') as statement_id,
    known_from,
    known_to
from (
    {{ row_versions(
        'RETAILTRANSACTIONSALESTRANS',
        ['STORE', 'ITEMID', 'QTY', 'NETAMOUNT', 'TRANSDATE', 'TRANSACTIONSTATUS', 'STATEMENTID'],
        first_known=first_night_after('CREATEDDATETIME')
    ) }}
) as versions
left join {{ ref('stg_ax__locations') }} as locations
    on {{ code('versions.STORE') }} = locations.store_number
left join {{ ref('till_statuses') }} as statuses
    on versions.TRANSACTIONSTATUS = statuses.code
where {{ is_goods('versions.ITEMID') }}
