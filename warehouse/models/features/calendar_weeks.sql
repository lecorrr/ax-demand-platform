-- Weeks and the days in them on which everybody shops, known years ahead.
{%- set is_on = 'calendar.day between events.first_day and events.last_day' %}
select
    {{ week_start('calendar.day') }} as week_start,
    count(case when events.event = 'black friday' and {{ is_on }} then 1 end) as black_friday_days,
    count(case when events.event = 'december gifts' and {{ is_on }} then 1 end) as december_gift_days
from (
    {{ all_days(
        "(select min(first_day) from " ~ ref('calendar_events') ~ ")",
        "(select max(last_day) from " ~ ref('calendar_events') ~ ")"
    ) }}
) as calendar
-- Every day with every event: BigQuery makes no outer join out of a span of days alone.
cross join {{ ref('calendar_events') }} as events
group by 1
-- The first and the last week of the list are cut off by it.
having count(distinct calendar.day) = 7
