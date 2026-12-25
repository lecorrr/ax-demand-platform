"""The warehouse beside what truly happened, which only an invented chain can tell.

No real installation can run this: that is why the chain keeps its own truth.
"""

# Papers may be posted days after the goods moved, so the last week is judged on its own.
STOCK = """
    select
        t.day <= (select max(business_day) from fct_stock_daily) - 7 as is_settled,
        count(*) as days,
        count(*) filter (coalesce(s.closing_units, 0) <> t.book_close) as different
    from truth as t
    left join fct_stock_daily as s
        on s.location_id = t.location_id and s.item_id = t.item_id and s.business_day = t.day
    where t.day <= (select max(business_day) from fct_stock_daily)
    group by 1
    order by 1 desc
"""
SALES = """
    select
        sum(t.sold) as units, sum(abs(coalesce(s.units_sold, 0) - t.sold)) as different
    from truth as t
    left join fct_sales_daily as s
        on s.location_id = t.location_id and s.item_id = t.item_id and s.business_day = t.day
    where t.day <= (select max(business_day) from fct_stock_daily) - 7
"""
