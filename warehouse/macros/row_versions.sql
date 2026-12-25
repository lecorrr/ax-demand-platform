{#
  Every version of every row of an AX table, with the nights it was known.

  known_from  the first landing that saw this version
  known_to    the first landing that no longer did, because the row had changed or was gone;
              9999-12-31 while the version is current
  first_seen  the landing that brought this version
  is_recorded false for a version the first landing found. Nobody watched before that landing, so
              `first_known` says from which night the version is taken as known; without it, always

  A landing holds the rows that changed (_op I, U, D) or the whole table (_op F). A row missing from
  a whole read is gone. A row whose columns are the same as before is the same version, whatever AX
  did to its other columns.

  A row that is gone was taken back, unless it satisfies `kept_when`, a condition on its columns. What
  was posted did happen, and AX lets go of it only when old papers are archived. Such a row stays, and
  `gone_since` is the first landing that missed it.
#}
{% macro row_versions(table, columns, first_known="date '1900-01-01'", kept_when=none) %}
with images as (

    select
        RECID as rec_id,
        {% for column in columns %}
        {{ column }},
        {% endfor %}
        {{ first_known }} as first_known,
        {% if kept_when %}
        coalesce({{ kept_when }}, false) as is_kept,
        {% endif %}
        _op,
        _night
    from {{ source('ax', table) }}

),

landings as (

    select
        _night,
        min(_night) over () as first_night,
        coalesce(
            min(case when mode = 'full' then _night end) over (
                order by _night rows between 1 following and unbounded following
            ),
            {{ forever() }}
        ) as next_whole_read
    from {{ source('ax', 'landed_tables') }}
    where table_name = '{{ table }}'

),

compared as (

    select
        images.*,
        landings.first_night,
        landings.next_whole_read,
        coalesce(lead(images._night) over history, {{ forever() }}) as next_image,
        {% if kept_when %}
        coalesce(
            min(case when images._op <> 'D' then images._night end) over (
                partition by images.rec_id
                order by images._night rows between 1 following and unbounded following
            ),
            {{ forever() }}
        ) as next_content,
        {% endif %}
        case
            when lag(images._op) over history is null then 1
            when lag(images._op) over history = 'D' then 1
            -- It was missing from a whole read in between.
            when lag(landings.next_whole_read) over history < images._night then 1
            {% for column in columns %}
            when images.{{ column }} is distinct from lag(images.{{ column }}) over history then 1
            {% endfor %}
            else 0
        end as starts_version
    from images
    inner join landings on images._night = landings._night
    window history as (partition by images.rec_id order by images._night)

),

numbered as (

    select
        *,
        sum(starts_version) over (
            partition by rec_id order by _night rows unbounded preceding
        ) as version
    from compared

),

spans as (

    select
        *,
        first_value(_night) over version_images as first_seen,
        first_value(first_known) over version_images as known_when_found,
        row_number() over (partition by rec_id, version order by _night desc) as images_after
    from numbered
    where _op <> 'D'
    window version_images as (
        partition by rec_id, version order by _night
        rows between unbounded preceding and unbounded following
    )

)

select
    rec_id,
    {% for column in columns %}
    {{ column }},
    {% endfor %}
    case
        when first_seen > first_night then first_seen
        else least(first_night, known_when_found)
    end as known_from,
    {% if kept_when %}
    case when is_kept then next_content else least(next_image, next_whole_read) end as known_to,
    case
        when is_kept and least(next_image, next_whole_read) < next_content
            then least(next_image, next_whole_read)
    end as gone_since,
    {% else %}
    least(next_image, next_whole_read) as known_to,
    {% endif %}
    first_seen,
    first_seen > first_night as is_recorded
from spans
where images_after = 1
{% endmacro %}


{#
  The last version of every row, deleted ones included. For rows that may be deleted, an order or a
  store that has closed, while older versions of what refers to them still need them. With a `key`
  one for each of its values, since AX can write the same thing anew as another row.
#}
{% macro last_versions(table, columns, key='rec_id') %}
select *
from ({{ row_versions(table, columns) }}) as versions
where true
qualify
    row_number() over (partition by {{ key }} order by known_to desc, known_from desc, rec_id desc) = 1
{% endmacro %}


{#
  Of versions that no other follows at once, what was known last: `gone_on` is the first night without
  it, and `back_on` the night it was there again.
#}
{% macro gone(relation, key) %}
select *
from (
    select
        *,
        known_to as gone_on,
        coalesce(lead(known_from) over (partition by {{ key }} order by known_from), {{ forever() }})
            as back_on
    from {{ relation }}
) as followed
where gone_on < back_on
{% endmacro %}


{#
  Joins versions that follow each other and say the same: an order that is collected, or a receipt
  whose statement is posted, moved no goods. `last_known` is a column of the newest of them.
#}
{% macro merge_versions(relation, key, content, last_known) %}
select
    {{ key }},
    {% for column in content %}
    {{ column }},
    {% endfor %}
    max({{ last_known }}) as {{ last_known }},
    min(known_from) as known_from,
    max(known_to) as known_to
from (
    select
        *,
        sum(starts_version) over (
            partition by {{ key }} order by known_from rows unbounded preceding
        ) as version
    from (
        select
            *,
            case
                when lag(known_to) over history is distinct from known_from then 1
                {% for column in content %}
                when {{ column }} is distinct from lag({{ column }}) over history then 1
                {% endfor %}
                else 0
            end as starts_version
        from {{ relation }}
        window history as (partition by {{ key }} order by known_from)
    ) as compared
) as numbered
group by {{ key }}, version, {{ content | join(', ') }}
{% endmacro %}


{#
  Over the versions of a table: the day on which rows with these columns were first there, or null when
  the first landing found them. The landing that sees a new row is in the night after that day.
#}
{% macro first_appeared(columns) -%}
  case
      when min(case when is_recorded then 1 else 0 end) over (partition by {{ columns }}) = 1
          then {{ add_days('min(first_seen) over (partition by ' ~ columns ~ ')', -1) }}
  end
{%- endmacro %}


{# The condition that an item is goods, and not a service. #}
{% macro is_goods(item) -%}
  not exists (
      select 1 from {{ ref('stg_ax__services') }} as services
      where services.item_id = {{ code(item) }}
  )
{%- endmacro %}


{# The date that stands for "still". A null would need a case of its own in every comparison. #}
{% macro forever() -%}
  date '9999-12-31'
{%- endmacro %}


{# The condition that a version was known on a night. #}
{% macro known_on(night, versions) -%}
  {{ versions }}.known_from <= {{ night }} and {{ night }} < {{ versions }}.known_to
{%- endmacro %}


{# The condition that a version is what AX says now. #}
{% macro is_current(versions) -%}
  {{ versions }}.known_to = {{ forever() }}
{%- endmacro %}


{# The condition that two versions were known at the same time on at least one night. #}
{% macro known_together(one, other) -%}
  {{ one }}.known_from < {{ other }}.known_to and {{ other }}.known_from < {{ one }}.known_to
{%- endmacro %}


{#
  From which night a ledger row is taken as known when the first landing found it already there. The
  ledger keeps only the moment of a row's last change, so older dates have to speak for it:
  - goods registered on a day were known the night after, whenever their papers were posted
  - an invoice posted after the goods came is the last change, and says nothing about the receipt,
    which is then taken as posted on its own day
  - otherwise the last change is the posting, up to the delay in `longest_posting_delay_days`
#}
{% macro ledger_first_known() -%}
  case
      when {{ possible_day('DATEINVENT') }} is not null then {{ add_days(possible_day('DATEINVENT'), 1) }}
      when {{ possible_day('DATEPHYSICAL') }} is null then {{ first_night_after('MODIFIEDDATETIME') }}
      when {{ ax_date('DATEFINANCIAL') }} > {{ possible_day('DATEPHYSICAL') }}
          then {{ add_days(possible_day('DATEPHYSICAL'), 1) }}
      else least(
          {{ first_night_after('MODIFIEDDATETIME') }},
          {{ add_days(possible_day('DATEPHYSICAL'), 1 + var('longest_posting_delay_days')) }}
      )
  end
{%- endmacro %}


{# The day in a column, or null when it is older than anything in AX can be. #}
{% macro possible_day(column) -%}
  case when {{ column }} >= date '{{ var("first_possible_day") }}' then cast({{ column }} as date) end
{%- endmacro %}


{#
  The versions in `relation` with the day that each says it happened on, `stated_on`, and the day it
  counts on, `believed_day`. A till that has lost its clock says 2000 and a slip of the finger says
  2062, and one such row would stretch the calendar by decades. So the stated day counts only if
  - it is not after the landing that saw it, and
  - it is not older than `longest_believable_delay_days`, or the first landing found it already there.
  Any other row counts on the day before it was first known, and `days_are_believable` names it.

  A day is judged on the night it was first stated. An invoice that is posted a year later is a new
  version of the row, and moves no goods.
#}
{% macro with_believed_days(relation, stated_on) %}
select
    *,
    case
        when stated_on is null then {{ add_days('known_from', -1) }}
        when stated_on > day_seen then {{ add_days('day_known', -1) }}
        when stated_on >= {{ add_days('day_seen', -1 * var('longest_believable_delay_days')) }}
            then stated_on
        when was_there and stated_on >= date '{{ var("first_possible_day") }}' then stated_on
        when day_known >= date '{{ var("first_possible_day") }}' then {{ add_days('day_known', -1) }}
        else {{ add_days('day_seen', -1) }}
    end as believed_day
from (
    select
        *,
        min(first_seen) over same_day as day_seen,
        min(known_from) over same_day as day_known,
        min(case when is_recorded then 1 else 0 end) over same_day = 0 as was_there
    from (select *, {{ stated_on }} as stated_on from {{ relation }}) as stated
    window same_day as (partition by rec_id, stated_on)
) as seen
{% endmacro %}
