-- What is left of every item in every place, restored from movements, beside the balance AX keeps. AX
-- has yet to take off till sales that wait for their statement and web orders that wait to be
-- collected. Apart from these units the two must be the same.
with restored as (

    select location_id, item_id, sum(units) as units
    from {{ ref('int_movement_versions') }} as movements
    where {{ is_current('movements') }}
    group by 1, 2

),

ax as (

    select location_id, item_id, sum(physical_units) as units
    from {{ ref('stg_ax__stock_balances') }}
    where is_for_sale
    group by 1, 2

),

not_posted as (

    select location_id, item_id, sum(units) as units
    from (
        select till_lines.location_id, till_lines.item_id, till_lines.units_sold as units
        from {{ ref('stg_ax__till_lines') }} as till_lines
        left join {{ ref('stg_ax__statements') }} as statements
            on till_lines.statement_id = statements.statement_id
            and {{ is_current('statements') }}
        where
            {{ is_current('till_lines') }}
            and till_lines.is_sale
            and statements.posted_on is null
        union all
        -- An order can be collected in parts. The ledger says which are still to come.
        select transactions.location_id, transactions.item_id, -transactions.units
        from {{ ref('stg_ax__stock_transactions') }} as transactions
        inner join {{ ref('stg_ax__sales_orders') }} as orders
            on transactions.document_id = orders.sales_order_id
            and orders.statement_id is null
            and {{ is_current('orders') }}
        where
            {{ is_current('transactions') }}
            and transactions.is_sale
            and not transactions.is_physical
    ) as waiting
    group by 1, 2

)

select
    coalesce(restored.location_id, ax.location_id) as location_id,
    coalesce(restored.item_id, ax.item_id) as item_id,
    {{ pieces('coalesce(restored.units, 0)') }} as restored_units,
    {{ pieces('coalesce(ax.units, 0)') }} as ax_units,
    {{ pieces('coalesce(not_posted.units, 0)') }} as units_not_posted
from restored
full join ax
    on restored.location_id = ax.location_id
    and restored.item_id = ax.item_id
left join not_posted
    on coalesce(restored.location_id, ax.location_id) = not_posted.location_id
    and coalesce(restored.item_id, ax.item_id) = not_posted.item_id
