-- Till receipt lines. A line is known from the night after the tills sent it; the statement that
-- posts it later changes nothing about the sale.
with versions as (

    {{ row_versions(
        'RETAILTRANSACTIONSALESTRANS',
        ['STORE', 'ITEMID', 'QTY', 'NETAMOUNT', 'TRANSDATE', 'TRANSACTIONSTATUS', 'STATEMENTID'],
        first_known=first_night_after('CREATEDDATETIME'),
        kept_when="STATEMENTID <> ''"
    ) }}

),

lines as (

    {{ with_believed_days('versions', 'cast(TRANSDATE as date)') }}

)

select
    lines.rec_id as till_line_id,
    locations.location_id,
    {{ code('lines.ITEMID') }} as item_id,
    lines.believed_day as business_day,
    lines.stated_on,
    -- AX writes a sale as a negative quantity and a return as a positive one.
    {{ pieces('greatest(-lines.QTY, 0)') }} as units_sold,
    {{ pieces('greatest(lines.QTY, 0)') }} as units_returned,
    {{ money('-lines.NETAMOUNT') }} as net_amount_uah,
    lines.TRANSACTIONSTATUS as status_code,
    -- What nobody has explained counts, and `sales_codes_are_known` blocks until somebody does.
    coalesce(statuses.is_sale, true) as is_sale,
    nullif({{ code('lines.STATEMENTID') }}, '') as statement_id,
    lines.known_from,
    lines.known_to,
    lines.gone_since,
    lines.is_recorded
from lines
left join {{ ref('stg_ax__locations') }} as locations
    on {{ code('lines.STORE') }} = locations.store_number
left join {{ ref('till_statuses') }} as statuses
    on lines.TRANSACTIONSTATUS = statuses.code
where {{ is_goods('lines.ITEMID') }}
