-- Price cuts, planned and past, as each night knew them.
with offers as (

    {{ row_versions(
        'RETAILPERIODICDISCOUNT',
        ['OFFERID', 'NAME', 'STATUS', 'PERIODICDISCOUNTTYPE', 'VALIDFROM', 'VALIDTO', 'CREATEDDATETIME'],
        first_known=first_night_after('CREATEDDATETIME')
    ) }}

),

lines as (

    {{ row_versions(
        'RETAILPERIODICDISCOUNTLINE', ['OFFERID', 'RETAILGROUPMEMBERLINE', 'DISCOUNTPERCENTORVALUE']
    ) }}

),

members as (

    {{ row_versions('RETAILGROUPMEMBERLINE', ['PRODUCT']) }}

),

known as (

    select
        lines.rec_id as line_id,
        {{ code('offers.OFFERID') }} as offer_id,
        offers.NAME as offer_name,
        items.item_id,
        {{ money('lines.DISCOUNTPERCENTORVALUE') }} as discount_percent,
        -- Nobody paid less before the offer was entered, and one without an end runs until it is ended.
        coalesce({{ ax_date('offers.VALIDFROM') }}, {{ kyiv_day('offers.CREATEDDATETIME') }}) as first_day,
        coalesce({{ ax_date('offers.VALIDTO') }}, {{ forever() }}) as last_day,
        greatest(offers.known_from, lines.known_from, members.known_from, items.known_from)
            as known_from,
        least(offers.known_to, lines.known_to, members.known_to, items.known_to) as known_to
    from offers
    inner join lines
        on {{ code('offers.OFFERID') }} = {{ code('lines.OFFERID') }}
        and {{ known_together('offers', 'lines') }}
    inner join members
        on lines.RETAILGROUPMEMBERLINE = members.rec_id
        and {{ known_together('offers', 'members') }}
        and {{ known_together('lines', 'members') }}
    -- An offer can be there before its product is an item of this company.
    inner join {{ ref('stg_ax__items') }} as items
        on members.PRODUCT = items.product_id
        and {{ known_together('offers', 'items') }}
        and {{ known_together('lines', 'items') }}
        and {{ known_together('members', 'items') }}
    -- An enabled offer (1) that takes a percentage off (2).
    where offers.STATUS = 1 and offers.PERIODICDISCOUNTTYPE = 2

),

given_up as (

    {{ gone('known', 'line_id') }}

)

select
    offer_id,
    offer_name,
    item_id,
    discount_percent,
    first_day,
    last_day,
    known_from,
    known_to
from known
union all
-- An offer that is switched off or deleted ended on the day before the night that missed it. Until then
-- customers paid the lower price.
select
    offer_id,
    offer_name,
    item_id,
    discount_percent,
    first_day,
    least(last_day, {{ add_days('gone_on', -1) }}) as last_day,
    gone_on as known_from,
    back_on as known_to
from given_up
where first_day < gone_on
