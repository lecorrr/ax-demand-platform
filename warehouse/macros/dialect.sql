{#
  Everything DuckDB and BigQuery write differently. Models use these macros and are otherwise the
  same on both.
#}

{#
  A code as AX compares it: case and trailing spaces do not count, and a tab does. Left to itself
  BigQuery would take off the tab too.
#}
{% macro code(column) -%}
  upper(rtrim({{ column }}, ' '))
{%- endmacro %}

{# AX writes "no date" as 1900-01-01. #}
{% macro ax_date(column) -%}
  nullif(cast({{ column }} as date), date '1900-01-01')
{%- endmacro %}

{# The calendar day in Kyiv of a moment that AX keeps in UTC. #}
{% macro kyiv_day(moment) %}{{ return(adapter.dispatch('kyiv_day', 'axdemand')(moment)) }}{% endmacro %}

{% macro default__kyiv_day(moment) -%}
  cast(timezone('Europe/Kyiv', timezone('UTC', {{ moment }})) as date)
{%- endmacro %}

{% macro bigquery__kyiv_day(moment) -%}
  date(timestamp({{ moment }}), 'Europe/Kyiv')
{%- endmacro %}

{# The first landing, at 05:00 in Kyiv, that sees a change made at this moment. #}
{% macro first_night_after(moment) %}{{ return(adapter.dispatch('first_night_after', 'axdemand')(moment)) }}{% endmacro %}

{% macro default__first_night_after(moment) -%}
  cast(timezone('Europe/Kyiv', timezone('UTC', {{ moment }})) - interval 5 hour as date) + 1
{%- endmacro %}

{% macro bigquery__first_night_after(moment) -%}
  date_add(
    date(datetime_sub(datetime(timestamp({{ moment }}), 'Europe/Kyiv'), interval 5 hour)),
    interval 1 day
  )
{%- endmacro %}

{# Whole days from the first date to the second. #}
{% macro days_between(first, second) %}{{ return(adapter.dispatch('days_between', 'axdemand')(first, second)) }}{% endmacro %}

{% macro default__days_between(first, second) -%}
  ({{ second }} - {{ first }})
{%- endmacro %}

{% macro bigquery__days_between(first, second) -%}
  date_diff({{ second }}, {{ first }}, day)
{%- endmacro %}

{% macro add_days(day, number) %}{{ return(adapter.dispatch('add_days', 'axdemand')(day, number)) }}{% endmacro %}

{% macro default__add_days(day, number) -%}
  ({{ day }} + cast({{ number }} as integer))
{%- endmacro %}

{% macro bigquery__add_days(day, number) -%}
  date_add({{ day }}, interval {{ number }} day)
{%- endmacro %}

{# The Monday of the week a day is in. #}
{% macro week_start(day) %}{{ return(adapter.dispatch('week_start', 'axdemand')(day)) }}{% endmacro %}

{% macro default__week_start(day) -%}
  cast(date_trunc('week', {{ day }}) as date)
{%- endmacro %}

{% macro bigquery__week_start(day) -%}
  date_trunc({{ day }}, isoweek)
{%- endmacro %}

{# Every day from the first to the last, as rows of one column `day`. #}
{% macro all_days(first, last) %}{{ return(adapter.dispatch('all_days', 'axdemand')(first, last)) }}{% endmacro %}

{% macro default__all_days(first, last) -%}
  select cast(unnest(generate_series({{ first }}, {{ last }}, interval 1 day)) as date) as day
{%- endmacro %}

{% macro bigquery__all_days(first, last) -%}
  select day from unnest(generate_date_array({{ first }}, {{ last }})) as day
{%- endmacro %}

{# Each row once for every day from one of its columns to another, with that day as `day`. #}
{% macro every_day_of(rows, first, last) %}{{ return(adapter.dispatch('every_day_of', 'axdemand')(rows, first, last)) }}{% endmacro %}

{% macro default__every_day_of(rows, first, last) -%}
  select *, cast(unnest(generate_series({{ first }}, {{ last }}, interval 1 day)) as date) as day
  from {{ rows }}
{%- endmacro %}

{% macro bigquery__every_day_of(rows, first, last) -%}
  select {{ rows }}.*, day
  from {{ rows }}
  cross join unnest(generate_date_array({{ rows }}.{{ first }}, {{ rows }}.{{ last }})) as day
{%- endmacro %}

{#
  AX keeps pieces and money in numeric(32,16). Pieces are whole, money has two decimals, and a rate
  has four. The rounding is written out, so that no number depends on what an engine does with the
  decimals that a type has no place for.
#}
{% macro pieces(column) -%}
  cast({{ column }} as bigint)
{%- endmacro %}

{% macro money(column) -%}
  cast(round({{ column }}, 2) as {{ axdemand.decimals(2) }})
{%- endmacro %}

{# Units per day, or null when there were no days. #}
{% macro rate(units, days) -%}
  cast(round({{ units }} / nullif({{ days }}, 0), 4) as {{ axdemand.decimals(4) }})
{%- endmacro %}

{#
  The type of a number that was rounded to so many decimals. In BigQuery the column of a table can have
  numeric(18, 2), and a cast cannot.
#}
{% macro decimals(places) %}{{ return(adapter.dispatch('decimals', 'axdemand')(places)) }}{% endmacro %}

{% macro default__decimals(places) %}{{ return('numeric(18, ' ~ places ~ ')') }}{% endmacro %}

{% macro bigquery__decimals(places) %}{{ return('numeric') }}{% endmacro %}

{# dbt's own. It learns the types of a contract from a query that casts nothing to each of them. #}
{% macro bigquery__get_empty_schema_sql(columns) %}
  {%- set types = {} -%}
  {%- for name, column in columns.items() -%}
    {%- do types.update({name: dict(column, data_type=column.data_type.partition('(')[0])}) -%}
  {%- endfor -%}
  {{ return(dbt.bigquery__get_empty_schema_sql(types)) }}
{% endmacro %}

{#
  How a table is laid out that has a row for every day of an item in a place. In BigQuery a question about
  some months or about one item then reads no others. By month, because a query there may fill 4,000
  partitions at most, and AX has more days than that after eleven years. DuckDB skips by itself what it
  need not read.
#}
{% macro daily_table() %}{{ return(adapter.dispatch('daily_table', 'axdemand')()) }}{% endmacro %}

{% macro default__daily_table() %}{{ return({}) }}{% endmacro %}

{% macro bigquery__daily_table() %}
  {{ return({
    'partition_by': {'field': 'business_day', 'data_type': 'date', 'granularity': 'month'},
    'cluster_by': ['location_id', 'item_id'],
  }) }}
{% endmacro %}
