-- Sales orders, and the statement behind the ones that AX made out of till receipts.
with orders as (

    {{ last_versions('SALESTABLE', ['SALESID', 'SALESTYPE']) }}

),

retail_halves as (

    {{ last_versions('RETAILSALESTABLE', ['SALESTABLE', 'STATEMENTID']) }}

)

select
    {{ code('orders.SALESID') }} as sales_order_id,
    orders.SALESTYPE as type_code,
    nullif({{ code('retail_halves.STATEMENTID') }}, '') as statement_id
from orders
left join retail_halves
    on orders.rec_id = retail_halves.SALESTABLE
left join {{ ref('sales_order_types') }} as types
    on orders.SALESTYPE = types.code
-- With a journal or a quotation nobody has bought anything yet.
where not coalesce(types.is_draft, false)
