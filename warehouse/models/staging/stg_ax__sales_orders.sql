-- Sales orders, and the statement behind the ones that AX made out of till receipts.
with orders as (

    {{ last_versions('SALESTABLE', ['SALESID', 'SALESTYPE']) }}

),

retail_halves as (

    {{ last_versions('RETAILSALESTABLE', ['SALESTABLE', 'STATEMENTID']) }}

)

select
    {{ code('orders.SALESID') }} as sales_order_id,
    nullif({{ code('retail_halves.STATEMENTID') }}, '') as statement_id
from orders
left join retail_halves
    on orders.rec_id = retail_halves.SALESTABLE
-- A journal (0) and a quotation (1) are drafts: nobody has bought anything yet.
where orders.SALESTYPE not in (0, 1)
