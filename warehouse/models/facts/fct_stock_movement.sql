-- Every movement that changed how much there is to sell, as known last night.
select
    movements.movement_id,
    movements.movement_type,
    movements.document_id,
    movements.location_id,
    movements.item_id,
    movements.stock_day,
    movements.units,
    movements.known_from as first_known_on
from {{ ref('int_movement_versions') }} as movements
where {{ is_current('movements') }}
