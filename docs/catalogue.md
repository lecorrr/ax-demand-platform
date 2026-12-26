# Catalogue

Written by `axd catalogue write` from the dbt project. Change the project, not this page.

The dataset for data science is at version 1 of its contract (`warehouse/contracts/forecast_dataset.json`).

| Model | One row is | Owner |
| ----- | ---------- | ----- |
| [dim_item](#dim_item) | item_id | Demand data (data engineering) |
| [dim_location](#dim_location) | location_id | Demand data (data engineering) |
| [fct_arrival](#fct_arrival) | purchase_line_id | Logistics |
| [fct_promotion_day](#fct_promotion_day) | item_id, business_day | Commerce |
| [fct_sales_daily](#fct_sales_daily) | location_id, item_id, business_day | Demand data (data engineering) |
| [fct_stock_daily](#fct_stock_daily) | location_id, item_id, business_day | Demand data (data engineering) |
| [fct_stock_movement](#fct_stock_movement) | movement_id | Demand data (data engineering) |
| [fct_stockout](#fct_stockout) | location_id, item_id, first_day | Supply Chain planning |
| [fct_store_day](#fct_store_day) | location_id, business_day | Demand data (data engineering) |
| [calendar_weeks](#calendar_weeks) | week_start | Demand data (data engineering) |
| [demand_features](#demand_features) | as_of, location_id, item_id | Demand data (data engineering) |
| [demand_season](#demand_season) | as_of, category_id, week_start | Demand data (data engineering) |
| [demand_targets](#demand_targets) | location_id, item_id, week_start | Demand data (data engineering) |
| [promotion_plan](#promotion_plan) | as_of, item_id, week_start | Demand data (data engineering) |

## dim_item

Items as AX last told of them, those it has deleted included.

- One row is: item_id
- Owner: Demand data (data engineering), demand-data@example.com
- Checks: places_and_items_are_known

| Column | Type | Meaning |
| ------ | ---- | ------- |
| item_id | string | The item, by its AX item number in upper case. |
| item_name | string | The search name in AX. |
| category_id | string | The buyer group. |
| launched_on | date | The first day any store was to carry it. |
| withdrawn_on | date | The last such day; empty while no end is set. |

## dim_location

Places that hold stock.

- One row is: location_id
- Owner: Demand data (data engineering), demand-data@example.com

| Column | Type | Meaning |
| ------ | ---- | ------- |
| location_id | string | The store or warehouse, by its AX warehouse code. |
| location_name | string | The name of the warehouse in AX. |
| location_kind | string | store, warehouse, quarantine or transit. |
| opened_on | date | The first business day the store's tills reported while it had goods. Empty for other places. |

## fct_arrival

Purchase order lines for the warehouse, promised, expected and received. What goes back to a supplier is not among them.

- One row is: purchase_line_id
- Owner: Logistics, logistics@example.com
- Measures defined here and nowhere else: units_ordered, eta_changes, days_late
- Read by: Weekly stockout review

| Column | Type | Meaning |
| ------ | ---- | ------- |
| purchase_line_id | bigint | RECID of the line's row in the inventory ledger. |
| purchase_order | string | The purchase order number. |
| location_id | string | The warehouse the goods go to. Empty while the order names none. |
| item_id | string | The item, by its AX item number in upper case. |
| units_ordered | bigint | Units on the line. |
| promised_on | date | The delivery date in AX. |
| carrier_eta | date | The carrier's latest estimate. Empty for suppliers who deliver themselves. |
| expected_on | date | The carrier's estimate, or the promise where there is none. |
| eta_changes | bigint | How many times the carrier has moved the date. |
| received_on | date | The day the goods were booked into the warehouse; empty while they are on the way. |
| days_late | bigint | Days from the promise to the arrival, or to the expected arrival. Negative is early. |

## fct_promotion_day

Items on promotion, day by day, from the first day of trade to 52 weeks ahead, as planned now.

- One row is: item_id, business_day
- Owner: Commerce, commerce@example.com
- Measures defined here and nowhere else: discount_percent

| Column | Type | Meaning |
| ------ | ---- | ------- |
| item_id | string | The item, by its AX item number in upper case. |
| business_day | date | A day of trade in Kyiv time. |
| offer_id | string | The promotion in AX. |
| discount_percent | numeric(18, 2) | What is taken off the list price, in percent. |

## fct_sales_daily

Units sold of an item in a store on a business day, tills and web orders together. A web order counts on the day it is placed. Cancelled orders and voided lines do not count. As known last night.

- One row is: location_id, item_id, business_day
- Owner: Demand data (data engineering), demand-data@example.com
- Measures defined here and nowhere else: units_sold, web_units_sold, units_returned, net_sales_uah
- Checks: sales_volume_is_usual, sold_items_are_listed

| Column | Type | Meaning |
| ------ | ---- | ------- |
| location_id | string | The store or warehouse, by its AX warehouse code. |
| item_id | string | The item, by its AX item number in upper case. |
| business_day | date | A day of trade in Kyiv time. |
| units_sold | bigint | Units sold at the tills and on the web. Returns are not taken off. |
| web_units_sold | bigint | The part of units_sold that was ordered on the web. |
| units_returned | bigint | Units brought back that day, to the tills or on a return order, whenever they were bought. |
| net_sales_uah | numeric(18, 2) | Sales without VAT, returns taken off, in hryvnias. |

## fct_stock_daily

How much of an item a place had to sell at the start and the end of a business day, restored from movements, and whether customers could buy it. As known last night.

- One row is: location_id, item_id, business_day
- Owner: Demand data (data engineering), demand-data@example.com
- Measures defined here and nowhere else: opening_units, closing_units
- Checks: sold_items_are_listed, stock_is_not_negative, stores_reported_yesterday
- Read by: Weekly stockout review

| Column | Type | Meaning |
| ------ | ---- | ------- |
| location_id | string | The store or warehouse, by its AX warehouse code. |
| item_id | string | The item, by its AX item number in upper case. |
| business_day | date | A day of trade in Kyiv time. |
| is_listed | boolean | Whether the assortment says that the store should carry the item that day. |
| opening_units | bigint | Units for sale before the day's first movement. Below zero when a document is missing. |
| closing_units | bigint | Units for sale after the day's last movement. |
| availability | string | in_stock: something was left at closing. sold_out: there was something to sell and it went. out_of_stock: nothing to sell all day. not_reported: the store's tills have not been heard from, so the day's sales are unknown. |

## fct_stock_movement

Every movement that changed how much there is to sell: tills, web orders, transfers, purchases, counts, adjustments. As known last night.

- One row is: movement_id
- Owner: Demand data (data engineering), demand-data@example.com
- Measures defined here and nowhere else: units

| Column | Type | Meaning |
| ------ | ---- | ------- |
| movement_id | string | Where the movement comes from and its RECID there. |
| movement_type | string | till sale, web order, web order cancelled, or the ledger's own kind. |
| document_id | string | The AX document behind it; empty for a till sale whose statement is not posted. |
| location_id | string | The store or warehouse, by its AX warehouse code. |
| item_id | string | The item, by its AX item number in upper case. |
| stock_day | date | The business day on which the stock changed. |
| units | bigint | Units in, or out when negative. |
| first_known_on | date | The first night that knew the movement as it is now. Later than the day after when papers were late. |

## fct_stockout

Unbroken runs of days on which a store should have had an item and had nothing to sell. What the shelf lacks while AX still counts it, such as stolen goods, cannot be seen here.

- One row is: location_id, item_id, first_day
- Owner: Supply Chain planning, supply-chain@example.com
- Measures defined here and nowhere else: days, usual_units_per_day, estimated_missed_units
- Read by: Weekly stockout review

| Column | Type | Meaning |
| ------ | ---- | ------- |
| location_id | string | The store or warehouse, by its AX warehouse code. |
| item_id | string | The item, by its AX item number in upper case. |
| first_day | date | The first day with nothing to sell. |
| last_day | date | The last such day so far. |
| days | bigint | Length of the run in days. |
| is_over | boolean | Whether the item came back, or left the assortment, before the last business day. |
| usual_units_per_day | numeric(18, 4) | Units sold per day the item could be bought, over the 91 days before. Empty when it could not be bought at all. |
| estimated_missed_units | numeric(18, 4) | days times usual_units_per_day. An estimate, and a low one: items run out when they sell better than usual. |

## fct_store_day

Every day since a store opened: whether its tills were heard from, and whether its statement is posted. It tells a day without sales from a day without a report.

- One row is: location_id, business_day
- Owner: Demand data (data engineering), demand-data@example.com
- Measures defined here and nowhere else: is_reported
- Checks: ax_has_news, sales_volume_is_usual, statements_are_posted, stores_reported_yesterday

| Column | Type | Meaning |
| ------ | ---- | ------- |
| location_id | string | The store or warehouse, by its AX warehouse code. |
| business_day | date | A day of trade in Kyiv time. |
| is_reported | boolean | Whether anything has come from the store's tills for that day. |
| reported_on | date | The first night that knew it. |
| statement_id | string | The store's statement for the day, once it is calculated. |
| statement_posted_on | date | When the statement was posted and the day's sales reached the inventory ledger. |

## calendar_weeks

Weeks and the days in them on which everybody shops, known years ahead.

- One row is: week_start
- Owner: Demand data (data engineering), demand-data@example.com
- Measures defined here and nowhere else: black_friday_days, december_gift_days
- Read by: Demand forecast (axdemand.ml)

| Column | Type | Meaning |
| ------ | ---- | ------- |
| week_start | date | The Monday a week starts on. |
| black_friday_days | bigint | Days from the Thursday to the Sunday around the last Friday of November. |
| december_gift_days | bigint | Days from 5 to 31 December. |

## demand_features

What was known about each listed series on the morning of a snapshot. Snapshots are the first Monday of each month before the first landing, and every Monday since.

- One row is: as_of, location_id, item_id
- Owner: Demand data (data engineering), demand-data@example.com
- Measures defined here and nowhere else: units_1w, units_4w, units_13w, units_52w, available_days_1w, available_days_4w, available_days_13w, available_days_52w, unreported_days_1w, item_units_4w, item_units_52w, item_available_days_4w, item_available_days_52w, promotion_days_4w, stock_units, list_price_uah, days_listed
- Read by: Demand forecast (axdemand.ml)

| Column | Type | Meaning |
| ------ | ---- | ------- |
| as_of | date | The morning the row describes. Nothing learnt later is in it. |
| location_id | string | The store, by its AX warehouse code. |
| item_id | string | The item, by its AX item number in upper case. |
| category_id | string | The item's buyer group on that morning. Items move to another one. |
| is_recorded | boolean | False for snapshots older than the first landing. What was known then is worked out from AX's own dates, and is right except for papers posted late. |
| days_listed | bigint | Days since the store was first to carry the item. |
| units_1w | bigint | Units sold in the 7 days before. |
| available_days_1w | bigint | Of those 7 days, the ones on which the item could be bought. |
| units_4w | bigint | Units sold in the 28 days before. |
| available_days_4w | bigint | Of those 28 days, the ones on which the item could be bought. |
| units_13w | bigint | Units sold in the 91 days before. |
| available_days_13w | bigint | Of those 91 days, the ones on which the item could be bought. |
| units_52w | bigint | Units sold in the 364 days before. |
| available_days_52w | bigint | Of those 364 days, the ones on which the item could be bought. |
| unreported_days_1w | bigint | Days of the last 7 whose sales had not reached AX that morning. |
| item_units_4w | bigint | Units of the item sold in all stores in the 28 days before. |
| item_available_days_4w | bigint | Store days on which it could be bought, over the same 28 days. |
| item_units_52w | bigint | Units of the item sold in all stores in the 364 days before. |
| item_available_days_52w | bigint | Store days on which it could be bought, over the same 364 days. |
| promotion_days_4w | bigint | Days of the last 28 on which the item was on promotion. |
| stock_units | bigint | Units for sale in the store that morning. |
| list_price_uah | numeric(18, 2) | The list price that morning. |

## demand_season

How each category sold through the 52 weeks before a snapshot, as known then.

- One row is: as_of, category_id, week_start
- Owner: Demand data (data engineering), demand-data@example.com
- Measures defined here and nowhere else: category_units_sold, category_available_days
- Read by: Demand forecast (axdemand.ml)

| Column | Type | Meaning |
| ------ | ---- | ------- |
| as_of | date | The morning the row describes. Nothing learnt later is in it. |
| category_id | string | The buyer group, with the items that were in it on that morning. |
| week_start | date | The Monday a week starts on. |
| category_units_sold | bigint | Units sold in all stores in the week. |
| category_available_days | bigint | Days on which an item of the category could be bought in a store, added up. |

## demand_targets

What each listed series sold in each full week, and on how many days it could be bought: the numbers a forecast is trained on and compared with. As known last night.

- One row is: location_id, item_id, week_start
- Owner: Demand data (data engineering), demand-data@example.com
- Measures defined here and nowhere else: weekly_units_sold, available_days, sold_out_days, listed_days, unreported_days
- Read by: Demand forecast (axdemand.ml)

| Column | Type | Meaning |
| ------ | ---- | ------- |
| location_id | string | The store, by its AX warehouse code. |
| item_id | string | The item, by its AX item number in upper case. |
| week_start | date | The Monday a week starts on. |
| listed_days | bigint | Days of the week on which the store was to carry the item. |
| available_days | bigint | Listed days on which the item could be bought. Sales say nothing about the others. |
| sold_out_days | bigint | The available days that ended with nothing left, so more might have been sold. |
| unreported_days | bigint | Days whose sales have not reached AX. |
| weekly_units_sold | bigint | Units sold in the week, tills and web orders. |
| settled_on | date | The night since which the week has been known as it is now. A backtest uses only what was settled in its time. |

## promotion_plan

Promotions of the 52 weeks ahead, as planned on the morning of a snapshot.

- One row is: as_of, item_id, week_start
- Owner: Demand data (data engineering), demand-data@example.com
- Measures defined here and nowhere else: promotion_days, planned_discount_percent
- Read by: Demand forecast (axdemand.ml)

| Column | Type | Meaning |
| ------ | ---- | ------- |
| as_of | date | The morning the row describes. Nothing learnt later is in it. |
| item_id | string | The item, by its AX item number in upper case. |
| week_start | date | The Monday a week starts on. |
| promotion_days | bigint | Days of the week with a promotion. |
| planned_discount_percent | numeric(18, 2) | The largest discount of the week, in percent. |
