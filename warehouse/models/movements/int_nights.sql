-- The night the facts are worked out for: the last one, with everything as it is known now, over the
-- whole history.
with landed as (

    select max(_night) as last_night from {{ source('ax', 'landed_tables') }}

),

history as (

    select min(business_day) as first_business_day from {{ ref('int_sale_versions') }}

)

select
    'last night' as purpose,
    landed.last_night as as_of,
    history.first_business_day as first_day
from landed
cross join history
