# What is assumed about Dynamics AX

There is no free edition of Dynamics AX to build against. This project was made with a SQL Server
that has the tables of `src/axdemand/contracts/ax.toml` and rows as AX 2012 R3 would write them, for
an invented chain. No row of a real installation has gone through it.

So this page lists what the platform believes about AX, where that belief comes from, and a query
that settles it in a minute. Go through it with whoever knows the installation before the first
landing. Where the answer is different, the right column says which file changes.

## What to ask the database administrator for

```sql
alter database MicrosoftDynamicsAX set allow_snapshot_isolation on;
alter database MicrosoftDynamicsAX set change_tracking = on (change_retention = 7 days, auto_cleanup = on);

-- For each table with load = "changes" in ax.toml:
alter table dbo.INVENTTRANS enable change_tracking;

create user axd_reader for login axd_reader;
-- For each table in ax.toml, and the second line for those with load = "changes":
grant select on dbo.INVENTTRANS to axd_reader;
grant view change tracking on dbo.INVENTTRANS to axd_reader;
```

- **Snapshot isolation** keeps old versions of changed rows in `tempdb` while a landing reads. The
  landing takes minutes, so this is little, but `tempdb` should be watched on the first nights.
- **Change tracking** adds a small write to every change of the tracked tables. It is much lighter
  than change data capture and does not keep the values, only which row changed. Seven days of
  retention are a long weekend plus time to repair.
- **Maintenance** in AX has to be over before the landing begins, or to begin after it. SQL Server keeps
  old versions of rows and none of a table's description, so a rebuilt index, `update statistics` or an
  altered table ends every snapshot that has yet to read that table. An index that is rebuilt offline
  holds its table all the while. The statistics that SQL Server renews by itself do no harm.
- **The login** can read these tables and nothing else. Its first act each night is to compare the
  database with the contract, so a missing grant or a renamed column stops the landing by name.
- When AX synchronises its tables after a change of the model, it can create a table anew, and then
  tracking on it is off and the login may not read it. The landing says so. Switching both on again is
  enough: the next landing sees that changes are missing and reads the table whole. So it does after a
  `truncate`.
- Reading from a readable secondary replica instead of the primary has not been tried.

## Where the assumptions come from

- **documented**: Microsoft's documentation says so
- **published**: found in public queries or posts of people who run AX 2012
- **believed**: known from how such installations usually are; no public source was found

## Stock

| Assumption | Source | Check on the installation | If it is different |
| ---------- | ------ | ------------------------- | ------------------ |
| `REFERENCECATEGORY` 0 is a sales order, 3 a purchase, 13 a count, 15 quarantine, 21 and 22 a transfer order | documented (`InventTransType`) | `select REFERENCECATEGORY, count(*) from INVENTTRANSORIGIN group by REFERENCECATEGORY` | `seeds/movement_types.csv`. A code that is not there raises an incident |
| Code 4 is an inventory adjustment | published | the same query, and one document of each code | the same file |
| Goods have moved when `STATUSISSUE` is 1, 2 or 3, or `STATUSRECEIPT` is 1, 2 or 3 | documented (`StatusIssue`, `StatusReceipt`) | the check `restored_stock_matches_ax` | `seeds/stock_statuses.csv` |
| Nobody posts a document that is dated more than half a year back, because the inventory periods are closed by then | believed | `select max(datediff(day, DATEPHYSICAL, CREATEDDATETIME)) from INVENTTRANSPOSTING`, or ask finance when periods are closed | `longest_believable_delay_days` in `dbt_project.yml` |
| Nothing in AX is dated before 2010, the empty date aside | believed: AX 2012 came out in 2011 | `select min(DATEPHYSICAL) from INVENTTRANS where DATEPHYSICAL > '1900-01-01'` | `first_possible_day` in `dbt_project.yml` |
| The day of a movement is `DATEINVENT` when it is filled, otherwise `DATEPHYSICAL` | published | movements where the two differ, against their documents | `stg_ax__stock_transactions` |
| `ITEMTYPE` 2 is a service, which is sold like goods and has no stock | documented (`ItemType`); the number is believed | `select ITEMTYPE, count(*) from INVENTTABLE group by ITEMTYPE` | `stg_ax__services`, `stg_ax__items` |
| Whatever is no service is a stocked product: its item model group says so, and AX keeps movements of it | believed | `select count(*) from INVENTMODELGROUPITEM i join INVENTMODELGROUP g on g.MODELGROUPID = i.MODELGROUPID and g.DATAAREAID = i.MODELGROUPDATAAREAID where g.STOCKEDPRODUCT = 0` | an item without stock that is sold has no movement to answer the sale, so *tills-differ-from-ledger* names it; `stg_ax__services` |
| Every combination of dimensions has a row in `INVENTDIM`, so a warehouse has one for each serial number, batch and colour, and one row names no warehouse | published | `select count(*) from INVENTDIM` | `stg_ax__places` |
| `INVENTLOCATIONTYPE` 0 is a warehouse one can sell from, 1 quarantine, 2 transit | documented (`InventLocationType`) | `select INVENTLOCATIONTYPE, count(*) from INVENTLOCATION group by INVENTLOCATIONTYPE` | `stg_ax__locations` |
| `PHYSICALINVENT` in `INVENTSUM` is the sum of the physical transactions, and it can drift from them | believed | the same check, on the first night | the check is the point of having both |
| Till sales reach the ledger only when a statement is posted, through sales orders AX creates | published | `select top 10 * from RETAILSALESTABLE where STATEMENTID <> ''` | `stg_ax__web_order_lines`, `int_movement_versions` |
| A statement posted twice, and the reversal of it, use the inventory lots of the first posting | believed | post and reverse one on a test company | `is_sale` in `stg_ax__stock_transactions` |
| Closing the inventory touches `MODIFIEDDATETIME` of old rows | believed | `select max(MODIFIEDDATETIME) from INVENTTRANS where DATEPHYSICAL < dateadd(month, -3, getdate())` | `longest_posting_delay_days` in `dbt_project.yml` |
| A posted movement, receipt or statement that is gone was archived. AX takes a posting back with another row and never by deleting one | published for the archive (the data management framework moves old orders with all their rows) | ask who archives, when and how | *posted-rows-gone* names what went, and *stock-differs-from-ax* the items whose balance went with it. An archive that leaves one row with the sum of many would count twice |
| Nothing had been archived before the first landing | believed | `select min(DATEPHYSICAL) from INVENTTRANS where DATEPHYSICAL > '1900-01-01'` beside the day the company went live | *stock-differs-from-ax* names every item with older stock on the first night. Each place and item then needs a movement for what it began with, in `int_movement_versions` |
| `INVENTTRANS` has a `MODIFIEDDATETIME`; `INVENTTRANSORIGIN` has none | published for the second | the contract check | without the first, history before the first landing takes the movement's own day as the day it was known |

## Sales

| Assumption | Source | Check on the installation | If it is different |
| ---------- | ------ | ------------------------- | ------------------ |
| A sale has a negative `QTY` in `RETAILTRANSACTIONSALESTRANS`, a return a positive one | published | `select sign(QTY), count(*) from RETAILTRANSACTIONSALESTRANS group by sign(QTY)` | `stg_ax__till_lines` |
| `TRANSACTIONSTATUS` 1 is a voided line, 4 a cancelled one, 5 one on hold and 6 one of the training mode: none of them is a sale. What 3 (concluded) stands for is left open, and blocks when it appears | documented (`RetailEntryStatus`); that the line has the status of its receipt is believed | `select TRANSACTIONSTATUS, count(*) from RETAILTRANSACTIONSALESTRANS group by TRANSACTIONSTATUS`, and one receipt of each | `seeds/till_statuses.csv` |
| `STORE` of a receipt and `STOREID` of a statement are the `STORENUMBER` of the store in `RETAILCHANNELTABLE`, which also names its warehouse. `CHANNELTYPE` 0 is a store with tills | published that the store table extends the channel table; the columns are believed | `select STORENUMBER, INVENTLOCATION, CHANNELTYPE from RETAILCHANNELTABLE` | `stg_ax__places`. The contract check names a missing column |
| Every store has a warehouse of its own | believed | `select INVENTLOCATION, count(*) from RETAILCHANNELTABLE where CHANNELTYPE = 0 group by INVENTLOCATION having count(*) > 1` | the check that a movement is there once fails; stock is then known per warehouse only |
| A store keeps its number and its warehouse as long as it is open. Once it has closed it may be deleted | believed | ask who sets up stores, and compare the table above after a month | *stock-differs-from-ax* names both places, and nothing is published until `stg_ax__locations` knows from when each was true |
| `CREATEDDATETIME` of a receipt line is when it reached the head office, in UTC | believed | a store that was offline: `CREATEDDATETIME` well after `TRANSDATE` | `stg_ax__till_lines`; without it, history before the first landing looks as if every receipt had come in time |
| `SALESSTATUS` 1 is open, 2 delivered, 3 invoiced, 4 cancelled | believed | `select SALESSTATUS, count(*) from SALESLINE group by SALESSTATUS` | `stg_ax__web_order_lines` |
| Web orders are sales orders without a `STATEMENTID` in `RETAILSALESTABLE`, on the warehouse of the store they are collected from | believed | ten orders of the web shop | `stg_ax__web_order_lines` |
| Invoiced orders and their lines stay for at least a night | documented: two parameters of accounts receivable, *Delete order line invoiced in total* and *Delete order after invoicing*, delete them at once | whether both are off | a line that a landing has seen is closed with what was delivered. One that was ordered, invoiced and deleted between two landings leaves only its movement: *stock-differs-from-ax* names the item, and `CUSTINVOICETRANS` has the line |
| `SALESTYPE` 0 is a journal and 1 a quotation. Both are drafts, and a draft can become an order and an order a draft. A return order has lines with negative quantities | documented (`SalesType`) | `select SALESTYPE, sign(QTYORDERED), count(*) from SALESLINE group by SALESTYPE, sign(QTYORDERED)` | `seeds/sales_order_types.csv`, `stg_ax__web_order_lines` |
| A store can have more than one statement for a day, when receipts came after the first was calculated | published | `select STOREID, STATEMENTDATE, count(*) from RETAILSTATEMENTTABLE group by STOREID, STATEMENTDATE having count(*) > 1` | `fct_store_day` |
| A line closed with less than was ordered keeps `QTYORDERED`, and its lot in the ledger has what was delivered | believed | an order of which a part was cancelled at the counter | `stg_ax__web_order_lines` |
| A statement does not keep the moment it was created | believed | the columns of `RETAILSTATEMENTTABLE` | `int_reported_store_days` |

## Assortment, prices and promotions

| Assumption | Source | Check on the installation | If it is different |
| ---------- | ------ | ------------------------- | ------------------ |
| `RETAILASSORTMENTLOOKUP.LINETYPE` 0 puts a product into an assortment and 1 takes it out of all that its stores carry | believed | one assortment with an exclusion | `stg_ax__listings`, `demand_features` |
| A line without a `VALIDFROM` holds since the first goods of that item came to the store | believed | `select count(*) from RETAILASSORTMENTLOOKUP where VALIDFROM < '2000-01-02'` | `int_listings` |
| A line that AX deletes was right until that night: processing an assortment writes its lines anew, and the next season's assortment replaces this one | believed | the RECIDs of one assortment before and after it is processed | `stg_ax__listings` |
| A store opens on the first day that its tills report while there are goods in it, whatever its assortment says | believed | `OPENFROM` in `RETAILSTORETABLE`, where the chain fills it in | `int_openings` |
| Of several price agreements valid on a day AX takes the lowest, and none of them is a price for ten pieces or for one store | documented (`PriceDisc`), the second half believed | `select count(*) from PRICEDISCTABLE where RELATION = 4 and (QUANTITYAMOUNTFROM > 1 or ACCOUNTCODE <> 2)` | `demand_features`, `stg_ax__prices` |
| Sales prices are trade agreements with `RELATION` 4, `ITEMCODE` 0 and `ACCOUNTCODE` 2, valid from `FROMDATE` | believed | the price of ten items | `stg_ax__prices` |
| A promotion counts when `STATUS` is 1 and `PERIODICDISCOUNTTYPE` 2, and its value is a percentage | believed | one promotion of each type the chain uses | `stg_ax__promotions` |
| A promotion without a `VALIDFROM` holds from the day it was entered, and one without a `VALIDTO` until somebody ends it | believed | `select count(*) from RETAILPERIODICDISCOUNT where VALIDFROM < '2000-01-02' or VALIDTO < '2000-01-02'` | `stg_ax__promotions` |
| A promotion line points at a product, not at a whole category | believed | `select count(*) from RETAILGROUPMEMBERLINE where PRODUCT = 0` | `stg_ax__promotions` |

## Everything

| Assumption | Source | Check on the installation | If it is different |
| ---------- | ------ | ------------------------- | ------------------ |
| Dates and times AX sets itself are in UTC, business dates are local and have no time | documented | a receipt from just after midnight | `nights.py` and the macro `first_night_after` |
| An empty date is 1900-01-01 | documented | none needed | `ax_date` in `dialect.sql` |
| The chain is one company (`DATAAREAID`) in one partition, and its items are not in a virtual company | believed | `select DATAAREAID, count(*) from INVENTTABLE group by DATAAREAID` | `AXD_AX_COMPANY`; items in a virtual company need a change to `sources/ax.py` |
| Codes that differ only in case or trailing spaces are the same code. A space in front, a tab or a line break makes another one | the usual collations of SQL Server compare so | `select databasepropertyex('MicrosoftDynamicsAX', 'Collation')` | `code` in `dialect.sql` |
| Quantities are whole pieces | believed | the check `quantities_are_whole` | an item sold by the metre needs a unit of its own |
