"""The warehouse beside what truly happened, which only an invented chain can tell.

No real installation can run this: that is why the chain keeps its own truth.
"""

SALES = """
    select
        sum(t.sold) as units, sum(abs(coalesce(s.units_sold, 0) - t.sold)) as different
    from truth as t
    left join fct_sales_daily as s
        on s.location_id = t.location_id and s.item_id = t.item_id and s.business_day = t.day
    where t.day <= (select max(business_day) from fct_sales_daily) - 7
"""
