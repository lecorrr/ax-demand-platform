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
EMPTY_SHELVES = """
    select
        count(*) filter (is_empty) as empty, count(*) filter (is_empty and is_found) as found,
        count(*) filter (is_empty and not is_found and book_close > 0) as on_paper_only,
        count(*) filter (is_found and not is_empty) as wrongly_found
    from (
        select
            t.shelf_open = 0 and t.shelf_close = 0 and t.sold = 0 as is_empty,
            s.availability = 'out_of_stock' as is_found, t.book_close
        from truth as t
        inner join fct_stock_daily as s
            on s.location_id = t.location_id and s.item_id = t.item_id and s.business_day = t.day
        where t.listed
    )
"""
MISSED = """
    select
        (select sum(estimated_missed_units) from fct_stockout) as estimated,
        (
            select sum(t.demand - t.sold)
            from truth as t
            inner join fct_stock_daily as s
                on
                    s.location_id = t.location_id and s.item_id = t.item_id
                    and s.business_day = t.day
            where t.listed and s.availability = 'out_of_stock'
        ) as truly
"""
