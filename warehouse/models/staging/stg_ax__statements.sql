-- A store's statement for a day. Posting it copies the day's till sales into the inventory ledger.
select
    {{ code('versions.STATEMENTID') }} as statement_id,
    locations.location_id,
    cast(versions.STATEMENTDATE as date) as business_day,
    {{ ax_date('versions.POSTEDDATE') }} as posted_on,
    versions.known_from,
    versions.known_to,
    versions.is_recorded
from (
    {{ row_versions(
        'RETAILSTATEMENTTABLE',
        ['STATEMENTID', 'STOREID', 'STATEMENTDATE', 'POSTEDDATE'],
        first_known=first_night_after('MODIFIEDDATETIME')
    ) }}
) as versions
left join {{ ref('stg_ax__locations') }} as locations
    on {{ code('versions.STOREID') }} = locations.store_number
