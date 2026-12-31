# Architecture

The platform takes sales and stock movements out of Dynamics AX every night and turns them into the
dataset a demand forecast is trained and checked on: units sold, daily stock, out-of-stock periods,
and features as they were known on a given morning.

## What must never happen

1. Something learnt later gets into the dataset of an earlier Monday. A model would look better in its
   tests than it will ever be in use.
2. Numbers that are known to be wrong are published: while a critical check fails, or while the tables
   may be of two different nights.
3. A day on which nothing could be bought, or of which nothing is known, passes for a day without demand.
4. A change in AX is missed in silence. Either every change since the last landing is read, or the table
   is read whole and the manifest says why.
5. A file that was landed or published changes. What a model was trained on can be looked up for good.
6. Two computers that land into one lake make two of it, or lose a change between them.
7. BigQuery bills more than somebody has agreed to. What a build will read is known before it reads it.

## How much, how often, how fast

One company, one night a day. The stores report until midnight, a night starts at 05:00 in Kyiv, and
planners come at nine.

| | Demo chain | Large chain |
| - | ---------- | ----------- |
| Stores and items | 12 and 120 | 100 and 150 |
| Rows of AX on the first night, four years of them | 1.4 million | 16.9 million |
| Item-days of stock | 1.4 million | 15.2 million |
| First Monday, from AX to the forecast | 44 s | 116 s |
| An ordinary night | 32 s | 78 s |
| Memory at most, all processes together | 1.1 GB | 4.2 GB |
| On disk after the first Monday, without the chain's own files | 0.1 GB | 1.1 GB |
| What an ordinary night adds to the lake | 0.3 MB | 0.7 MB |

Measured on a virtual machine with four cores and 16 GB, with AX answered out of a file. From a SQL Server
in a container of 2.5 GB, the first landing of the large chain took one minute, the changes of a night 24
seconds, and the night after an archive of 11.8 million rows 48.

The whole warehouse is made anew every night, and one machine has hours to spare. That is why there is no
cluster here, no incremental model and no state that has to be repaired. It does not get slower with time:
a chain of five stores was taken through 400 nights, and four weeks with their Mondays took three minutes
at the start and three at the end.

## When a part fails

| Part | Does not answer | Is slow | Says the same twice | We are killed right after |
| ---- | --------------- | ------- | ------------------- | ------------------------- |
| SQL Server with AX | critical incident; Dagster tries three times in eight minutes; the next landing takes every change since the last one | a statement gets ten minutes. Reading a snapshot holds up nobody in AX | a version of a row that comes again is the same version | the folder of the night was not complete, so nobody sees it, and the position in AX is in the manifest of the last complete one |
| Carrier's API | four tries, then a warning; the night goes on with the shipments known before | 20 s for one wait, 15 minutes and 200 MB for all pages together | the last day is asked for again each night anyway; a shipment counts once. Pages that lead back to one another are noticed | the same |
| Warehouse file | dbt waits half a minute for whoever reads it, then a critical incident | the next night waits an hour for the lock | a build starts from the lake and not from what is there | the mark of a finished build is missing; nothing is published until a night has made it whole |
| MLflow | the dataset is published, training is missed with a warning, no forecast is made, since nobody knows which model is in use | 30 s for a request, four tries | a repeated training finds its run by what it was made from | the next training completes the run: one run, one version |
| Lake | every file is compared with its hash before a build, and every night has to be there: a critical incident, and nothing is built from what is left | reading a year of it again takes seconds | a copy of a night beside it is noticed: its rows would count twice | an unfinished folder has another name and is cleared away |
| Cloud Storage, if the lake is there | two minutes of tries for each file, then as with AX: an incident, and Dagster tries again. Nothing is built, since the copy may be behind | a minute for an answer; eight files are on their way at a time | the same file under its name is the answer that got lost, and is no error. Another one under that name is refused | files that no manifest names, so nobody reads them. The night is there from the moment its manifest is |
| BigQuery, if the warehouse is there | a critical incident, and Dagster tries three times in eight minutes. The tables of the last build are still there | 15 minutes for a job | every night is loaded from the beginning, and a job replaces a table | a table is the old one or the new one. The mark of a finished build is missing, as with DuckDB |
| Published folder | | | a date that is published stays as it is | the same |
| The machine, or Dagster's daemon | no night begins, and nothing here can say so: `axd status --check`, asked from outside in the morning, fails | | | the next night takes the days that were missed |
| Disk | a build that has no room for its tables beside the old ones does not begin, and there is an incident while there is still room for one. If something else fills the disk meanwhile, the night ends with an error that says so, and with no incident: there is no room to write one | | | the next night goes on from the folders that are whole |

Two nights at once: the second waits for the first at every step. What is landed or published by then
stays as it is, and the warehouse is made once more. While a build reads the lake nothing lands, so all
its tables are of the same nights. `make drill` breaks four of these parts on purpose,
and `tests/test_processes.py` kills a landing and a training after each of their calls, and a night in
the middle of its build.

Two computers have no lock in common. With the lake in a bucket a night takes the next number in a log,
which only one of them can get, and the other goes on from there. `make drill-cloud` shows it.
`tests/test_cloud_lake.py` lets another computer land before each call of a landing, and
`tests/test_lake_histories.py` looks for an order of nights, deaths and lost disks that goes wrong.

## The one idea everything follows from

Every row carries two times: the business day it is about, and the night the platform first knew it.
"Now" is only the special case "as known last night". Daily stock, features and training rows are all
built from the same versions of rows, so a dataset as of 14 September can be made again in December and
comes out the same, late postings and deletions included.

History that was in AX before the first landing is the exception. Nobody watched it being written, so
the creation and change times that AX keeps on its rows stand in for the nights, and those rows are
marked `is_recorded = false`. [Decision 2](docs/decisions/0002-every-row-has-two-times.md) says more.

## Words

| Word | Meaning |
| ---- | ------- |
| night | the landing at 05:00 in Kyiv on that date. It sees every change committed before it |
| business day | a day of trade in the stores. Night `N` is the first that can know all of day `N - 1` |
| known from | the first night a version of a row was seen |
| as of `N` | using only versions known on night `N`, and business days before `N` |
| series | one item in one store |
| listed | the assortment says that this store should carry this item on this day |
| out of stock | listed, nothing there at opening, nothing came, nothing sold, nothing there at closing |
| sold out | there was something to sell, and nothing was left at closing |
| not reported | the store's tills have not been heard from, so nobody knows |

## Modules

The Python code is in `src/axdemand`. A module may import only from the rows below its own, and
`lint-imports`, a step of `make check`, enforces that.

| Module | What it owns |
| ------ | ------------ |
| `cli` | the `axd` command: parses arguments and calls what they ask for |
| `play` | lets the invented chain's nights pass, with the platform working through each |
| `orchestration` | Dagster: assets, checks, partitions, jobs, schedules. Nothing else imports it but the two above |
| `platform` | puts the parts together from the settings, and holds the steps of a night |
| `simulator` | the invented chain: its customers, shelves and AX rows, its calendar, its faults and the true demand |
| `ml` | the forecast: training rows, the rule, the model, the backtest, MLflow. Reads published files only |
| `quality` | what the checks found, as incidents that open, repeat and are resolved |
| `landing` | one night's rows of every source, put into the lake as one folder |
| `cloud_lake` | the lake in a bucket: its log, and the copy of it on this computer |
| `cloud_warehouse` | the warehouse in BigQuery: whose it is, the landed files on their way in, the price of a build |
| `compare` | every row of one warehouse beside every row of the other |
| `explain` | one item in one store on one day: every document behind its stock |
| `datasets` | the files published for data science, their manifests and their promise not to change |
| `lake` | the landed nights, their manifests, their lock, and whether all of them are as they were written |
| `catalogue` | one fact, one grain, one owner: the rules for models, the contract, the catalogue page |
| `warehouse` | running dbt, the lock of a build, and reading what it has made: here, from a DuckDB file |
| `sources` | reading: AX on SQL Server through change tracking, the carrier's API |
| `bucket` | Cloud Storage: make an object that is not there yet, read, list |
| `bigquery` | BigQuery beside dbt: load files, price a query, say what a build was billed, hand out rows. Nothing but these two and `google_account` knows Google |
| `contracts` | what is expected of each AX table: columns, types, how it is loaded |
| `config`, `folders`, `nights`, `parquet`, `google_account` | the settings; folders that appear whole or not at all; the rules of the clock; how a Parquet file is written; as whom Google is asked |
| `errors` | what goes wrong in ways the platform knows. The command line turns them into a message |

[`warehouse/`](warehouse) is the dbt project. What a number means is written there and nowhere in
Python.

Three things that follow from the order: `landing` does not know there is a simulator, `ml` does not
know there is a warehouse, and nothing that makes a forecast can read the simulator's truth. Only
`axd sim judge` and the tests read it.

## Data flow

```
Dynamics AX (SQL Server) ─ change tracking ─┐
carrier's shipments API ─ updated since ────┤
                                            ▼
lake/<source>/night=N/*.parquet + manifest.json      every row as it was read, never changed;
                                            │        in Cloud Storage, or only on this disk
                                            ▼
staging      versions of rows: known_from, known_to; AX codes become words
                                            ▼
movements    sales and stock movements, one version after the other
                                            ▼
facts        one fact, one grain, one owner
                                            ▼
features     as known on each as_of
                                            ▼  checks: a critical one that fails stops the night here
published/forecast_dataset/v1/N/*.parquet + manifest.json     what data science reads
                                            ▼
backtest and model in MLflow ─▶ published/demand_forecast/v1/N/
```

The warehouse is made anew from the lake every time, in a DuckDB file or [in BigQuery](docs/bigquery.md). It can
be deleted, and nothing is lost.

### A landed night

A night is a folder of Parquet files with a manifest: rows, columns, hashes, up to which version of the
database AX was read, and which history of the database that version belongs to. The next night asks for
the changes since then. When SQL Server no longer has them, the database was restored from a backup, or
a night is gone from the lake, the table is read whole and the manifest says why.

### What to back up

`data/lake` is the one thing that nobody can make again: AX does not say what it knew last month. With
`AXD_LAKE` it is a copy of what is [in Cloud Storage](docs/google-cloud.md). Without, it needs one: its
folders never change, so `rsync --archive --ignore-existing data/lake/ BACKUP/` after a night copies only
that night, and never takes a damaged file over a good one. The same goes for `data/published`.
`incidents.db` and `mlflow/` are a history that would be missed. All the rest is made anew.

### What a sale is

A till sale counts on the day of its receipt, a web order on the day it was placed. The ledger gets a
till sale days later, when the store's statement is posted. Its rows are recognised by their inventory
lot, which starts with goods that leave on a sales order, and are left out of the stock. A check
compares both sides for every posted statement.

Tills know a store by its number, stock by the code of its warehouse. `RETAILCHANNELTABLE` holds both.
Everything is read for one company of AX (`AXD_AX_COMPANY`).

## The facts

| Model | One row is | Owner |
| ----- | ---------- | ----- |
| `fct_sales_daily` | a series on a business day with sales or returns | demand data |
| `fct_store_day` | a store on a business day: have its tills reported, is its statement posted | demand data |
| `fct_stock_movement` | one movement of goods that changed the stock | demand data |
| `fct_stock_daily` | a series on a business day: opening and closing stock, availability | demand data |
| `fct_stockout` | an unbroken run of out-of-stock days of a series | supply chain |
| `fct_arrival` | one expected or received line of a purchase order | logistics |
| `fct_promotion_day` | an item on a day it is on promotion, planned days included | commerce |

`dim_item` and `dim_location` say what an item and a place are, as AX last told. What data science gets is
`demand_features`, `demand_targets`, `demand_season` and `promotion_plan`;
[docs/forecast-dataset.md](docs/forecast-dataset.md) is the agreement about them.

A second model for the same fact, a measure defined twice, a grain without a test, or a model without
an owner fails `make check`. [docs/catalogue.md](docs/catalogue.md) is written from the project and
fails the check when it is out of date.

## What runs when

A partition in Dagster is a business day. It is landed at 05:00 of the next day, and on that night only:
AX says what is there now and not what was there before.

| Job | When | What |
| --- | ---- | ---- |
| `nightly` | Tuesday to Sunday | land the sources, rebuild the warehouse, run every check |
| `monday` | Monday | the same, then publish the dataset, train, backtest, forecast a year of weeks |
| `landing` | by hand | only land, when the warehouse can wait |
| `publish` | by hand | publish what the warehouse holds, once a person has resolved an incident |

- A step that fails opens an incident with an owner and a section of the [runbook](docs/runbook.md).
  When it works again, the incident closes by itself.
- All tables are made before any is checked, so they always show last night. When a critical check
  fails, nothing is published, and the dataset of last week stays where it is.
- The carrier is not critical: its old dates will do for a night.
- One build at a time holds locks of the operating system on the warehouse and on the lake, which are gone
  with the process however it ends. [Decision 9](docs/decisions/0009-a-lock-of-the-system-not-a-pool.md) says why
  it is not a pool of Dagster.

## The forecast

A rule makes the forecast for every item and week: units per day available, borrowed from all stores
where one store has too little, from the category where the item is new, times the season of the
category. A LightGBM model corrects weeks with a promotion and nothing else. Every training is judged
on past Mondays with what was known on them, and the model is used only when it beats four simpler ways.
A person can overrule that with `axd model use` or `axd model rule`, and their choice stands until
`axd model auto`. [Decision 6](docs/decisions/0006-a-rule-and-a-model-for-promotions.md) has the reasons.

## Decisions and what they cost

| Decision | Because | The price |
| -------- | ------- | --------- |
| [1](docs/decisions/0001-stock-is-restored-from-movements.md) Daily stock is the sum of movements | AX has the balance of now and no earlier one. Late papers correct the days they belong to | the ledger has to be complete. An unknown kind of movement stops the night |
| [2](docs/decisions/0002-every-row-has-two-times.md) Every row has its day and the nights it was known | a dataset as of a past Monday comes out the same whenever it is made | the models are harder to read, and stock days have 3% more rows |
| [3](docs/decisions/0003-change-tracking-and-a-snapshot.md) AX is read through change tracking, in one snapshot | deletions have no date, and some tables have no date at all | the database administrator has to switch on two settings |
| [4](docs/decisions/0004-sales-come-from-the-tills.md) Sales come from the tills | the ledger hears of them days later | whoever compares the stock with AX on screen must add what is not posted yet |
| [5](docs/decisions/0005-out-of-stock-is-its-own-state.md) Out of stock is a state of its own | an empty shelf teaches a forecast that nobody wants the item | a day on which an item ran out counts in full, so fast items are still a little too low |
| [6](docs/decisions/0006-a-rule-and-a-model-for-promotions.md) A rule everywhere, a model for promotion weeks | on a few pieces a month a model has little to learn | the model has a say in one unit of thirteen of the next quarter |
| [7](docs/decisions/0007-incidents-have-a-beginning-and-an-end.md) A failed check becomes an incident | a red line in a log has no owner and no end | data science gets last week's dataset instead of this week's |
| [8](docs/decisions/0008-files-that-do-not-change.md) Landed and published files never change | "which data was this trained on" needs an answer | the disk fills. Nothing removes old folders yet |
| [9](docs/decisions/0009-a-lock-of-the-system-not-a-pool.md) Locks of the operating system | a killed process must not keep the next one out | one machine only. For the lake, 11 takes over |
| [10](docs/decisions/0010-what-ax-deletes.md) What AX deletes can still have happened | an archived year must not take its sales back | a posting that somebody deletes by hand still counts, until the check of the stock names it |
| [11](docs/decisions/0011-the-log-is-the-lake.md) In a bucket a night counts when its manifest has a number | nothing appears whole in a bucket, and two computers may land | what a landing that was cut off has sent stays there, and every build needs an answer from Google |
| [12](docs/decisions/0012-bigquery-reads-the-whole-lake-every-night.md) BigQuery loads the whole lake every night, and prices the build first | nobody has to know what a table holds, and a mistake shows before the bill | every table is made anew, which a much larger chain would have to pay for |

Left out on purpose:

- **Streaming.** Orders to suppliers are made in the morning. Nobody would act on a sale at noon.
- **A feature store.** One team reads the features. A folder with a manifest and a contract is enough.
- **A model for all weeks.** It was tried: as good as the rule, and worse for new items.
- **Messages to a chat.** An incident waits in the book until somebody runs `axd status` or opens Dagster.
- **Accounts and roles.** Every port is open to this machine only. Whoever may read the files may read all.

## If this changes, that changes

| Change | Where it lands |
| ------ | -------------- |
| another AX version or a renamed column | `contracts/ax.toml` and that table's staging model |
| a new source | a client in `sources`, its landing, one staging model |
| another store than Google's | `bucket.py`, which has four methods; `tests/test_bucket.py` says what they promise |
| BigQuery instead of DuckDB | [settings, and nothing else](docs/bigquery.md). SQL that differs is in `warehouse/macros/dialect.sql` |
| a third place for the tables | another `Warehouse` beside `cloud_warehouse.py`, and its macros in `dialect.sql`. `axd compare` says whether it is right |
| a new feature | `demand_features.sql` and the contract: added columns are free, others need a new version |
| another model | `ml/model.py`; the backtest and what it is compared with stay as they are |
| another scheduler | `orchestration`; the steps are in `platform` and know nothing of it |

## Size

About 7,700 lines of Python and 800 of SQL in `src`, 5,300 lines of dbt with the unit tests of its models,
7,900 lines of tests, 350 of Terraform, and no file of code longer than 500. The invented chain, which a
company with a real AX would not need, is a third of `src`: 2,000 lines of Python, and 600 of SQL that turn
its days into rows of AX.
