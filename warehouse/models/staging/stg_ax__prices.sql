-- List prices, from the trade agreements for all customers.
select
    {{ code('ITEMRELATION') }} as item_id,
    {{ money('AMOUNT') }} as list_price_uah,
    coalesce({{ ax_date('FROMDATE') }}, date '1900-01-01') as valid_from,
    coalesce({{ ax_date('TODATE') }}, {{ forever() }}) as valid_to,
    known_from,
    known_to
from (
    {{ row_versions('PRICEDISCTABLE', [
        'RELATION', 'ITEMCODE', 'ITEMRELATION', 'ACCOUNTCODE', 'AMOUNT', 'CURRENCY', 'FROMDATE', 'TODATE'
    ]) }}
) as versions
-- A sales price (4) for one item (0) and every customer (2).
where RELATION = 4 and ITEMCODE = 0 and ACCOUNTCODE = 2 and CURRENCY = 'UAH'
