-- Units sold of an item in a store on a business day, tills and web orders together, as known last
-- night. A day without a row sold nothing, if fct_store_day says that the store reported.
{{ config(daily_table()) }}
select
    sales.location_id,
    sales.item_id,
    sales.business_day,
    {{ pieces('sum(sales.units_sold)') }} as units_sold,
    {{ pieces("sum(case when sales.channel = 'web' then sales.units_sold else 0 end)") }}
        as web_units_sold,
    {{ pieces('sum(sales.units_returned)') }} as units_returned,
    {{ money('sum(sales.net_amount_uah)') }} as net_sales_uah
from {{ ref('int_sale_versions') }} as sales
inner join {{ ref('int_nights') }} as nights
    on nights.purpose = 'last night'
    -- The day that has only just begun is left out.
    and sales.business_day < nights.as_of
where {{ is_current('sales') }}
group by 1, 2, 3
