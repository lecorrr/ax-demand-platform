-- A store's statement for a day. Posting it copies the day's till sales into the inventory ledger.
with versions as (

    {{ row_versions(
        'RETAILSTATEMENTTABLE',
        ['STATEMENTID', 'STOREID', 'STATEMENTDATE', 'POSTEDDATE'],
        first_known=first_night_after('MODIFIEDDATETIME'),
        kept_when=ax_date('POSTEDDATE') ~ ' is not null'
    ) }}

),

statements as (

    {{ with_believed_days('versions', 'cast(STATEMENTDATE as date)') }}

)

select
    statements.rec_id as statement_rec_id,
    {{ code('statements.STATEMENTID') }} as statement_id,
    locations.location_id,
    statements.believed_day as business_day,
    statements.stated_on,
    {{ ax_date('statements.POSTEDDATE') }} as posted_on,
    statements.known_from,
    statements.known_to,
    statements.gone_since,
    statements.is_recorded
from statements
left join {{ ref('stg_ax__locations') }} as locations
    on {{ code('statements.STOREID') }} = locations.store_number
