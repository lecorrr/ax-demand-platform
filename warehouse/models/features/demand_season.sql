-- How each category's sales moved through the 52 weeks before a snapshot, as known then: the way to
-- "the same week last year" without the noise of a single series.
select
    known.as_of,
    items.category_id,
    {{ week_start('known.business_day') }} as week_start,
    {{ pieces('sum(known.units_sold)') }} as category_units_sold,
    {{ pieces('sum(known.available_days)') }} as category_available_days
from {{ ref('int_known_days') }} as known
inner join {{ ref('stg_ax__items') }} as items
    on known.item_id = items.item_id
    and items.known_from <= known.as_of
    and known.as_of < items.remembered_to
where known.is_listed
group by 1, 2, 3
