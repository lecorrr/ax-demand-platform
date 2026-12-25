-- Sales orders, and the statement behind the ones that AX made out of till receipts.
with orders as (

    {{ last_versions('SALESTABLE', ['SALESID']) }}

),

retail_halves as (

    {{ last_versions('RETAILSALESTABLE', ['SALESTABLE', 'STATEMENTID']) }}

)

select
    orders.SALESID as sales_order_id,
    nullif(retail_halves.STATEMENTID, '') as statement_id
from orders
left join retail_halves
    on orders.rec_id = retail_halves.SALESTABLE
