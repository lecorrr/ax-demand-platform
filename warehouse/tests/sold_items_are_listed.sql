{{ config(
    severity='warn',
    meta={'runbook': 'sold-but-not-listed', 'dagster': {'ref': {'name': 'fct_sales_daily'}}}
) }}
-- A store sold something that its assortment does not have. The forecast would leave it out.
select sales.location_id, sales.item_id, sales.business_day, sales.units_sold
from {{ ref('fct_sales_daily') }} as sales
inner join {{ ref('fct_stock_daily') }} as stock
    on sales.location_id = stock.location_id
    and sales.item_id = stock.item_id
    and sales.business_day = stock.business_day
where
    sales.units_sold > 0
    and not stock.is_listed
    and sales.business_day >= (
        select {{ add_days('max(business_day)', -28) }} from {{ ref('fct_stock_daily') }}
    )
