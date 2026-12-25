-- Items as AX last told of them, and from when to when any store has carried them.
with listed as (

    select item_id, min(listed_from) as launched_on, max(listed_to) as withdrawn_on
    from {{ ref('int_listings') }} as listings
    where {{ is_current('listings') }} and not is_exclusion
    group by item_id

)

select
    items.item_id,
    items.item_name,
    items.category_id,
    listed.launched_on,
    -- AX writes "until further notice" as a date in 2154.
    case when listed.withdrawn_on < date '2100-01-01' then listed.withdrawn_on end as withdrawn_on
from {{ ref('stg_ax__items') }} as items
left join listed
    on items.item_id = listed.item_id
where items.remembered_to = {{ forever() }}
