-- Sales orders, as each night knew them, and the statement behind the ones that AX made out of till
-- receipts. An order that AX has deleted is remembered as it was.
with orders as (

    {{ row_versions('SALESTABLE', ['SALESID', 'SALESTYPE'], kept_when='true') }}

),

typed as (

    select
        orders.*,
        -- With a journal or a quotation nobody has bought anything yet.
        coalesce(types.is_draft, false) as is_draft,
        lag(types.is_draft) over (partition by orders.rec_id order by orders.known_from) as was_draft
    from orders
    left join {{ ref('sales_order_types') }} as types
        on orders.SALESTYPE = types.code

),

retail_halves as (

    {{ last_versions('RETAILSALESTABLE', ['SALESTABLE', 'STATEMENTID']) }}

)

select
    {{ code('typed.SALESID') }} as sales_order_id,
    typed.SALESTYPE as type_code,
    nullif({{ code('retail_halves.STATEMENTID') }}, '') as statement_id,
    -- The day on which a draft became this order.
    case when typed.was_draft then {{ add_days('typed.known_from', -1) }} end as turned_on,
    typed.known_from,
    typed.known_to
from typed
left join retail_halves
    on typed.rec_id = retail_halves.SALESTABLE
where not typed.is_draft
