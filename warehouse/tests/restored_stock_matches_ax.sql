{{ config(group='demand_data', meta={'runbook': 'stock-differs-from-ax'}) }}
-- The stock restored from movements must be the balance AX keeps, less what AX has yet to take off.
select location_id, item_id, restored_units, ax_units, units_not_posted
from {{ ref('int_stock_against_ax') }}
where restored_units <> ax_units - units_not_posted
