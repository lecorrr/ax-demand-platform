# Runbook

What to do about each trouble the platform can report. `axd incidents show NUMBER` names the
section, the owner and the first rows; the table `main_checks.<check>` in the warehouse, or
`axdemand_checks.<check>` in BigQuery, has up to 500 of them. A critical incident about the data keeps the
dataset, the model and the forecast from being published. A warning does not.

An incident ends by itself on the night its check passes again. Nobody has to close it.

| To | Run |
| -- | --- |
| see what is open, and how far each part is | `axd status` |
| hear of trouble without looking | `axd status --check`, each morning from outside (see below) |
| say that you look into it | `axd incidents acknowledge NUMBER --note "asked the AX team"` |
| run the night again | `axd night` |
| only rebuild the warehouse | `axd night --job nightly` |
| publish the week after a fix, on any day | `axd night --job monday` |
| publish although a check still fails | `axd incidents resolve NUMBER --note "why it will do"`, then `axd night --job publish` |

All of these are safe to repeat. A night that is landed is not read a second time, and files that
are published do not change. The last one is for a difference that is known and small: the reason
stays in the book, and the next build that finds it again opens a new incident that refers to it.

A night that fails says so in Dagster, and `axd night` ends with 1. A night that never began, because the
machine was off or Dagster's daemon had stopped, leaves no trace. `axd status --check` ends with 1 when
what is due by now is not there, and when an incident is critical. Have something that does not run on
this machine ask it, at an hour when the night is over.

Then start what was missed by hand. `axd night` takes every change since the last night that was landed.
After a missed Monday, `axd night --job publish` makes the dataset and the forecast of that Monday from
what had been known by then: without the sales and the stock of Sunday, so that a rate per day is right.
Dagster will show a run for the missed night that failed, because rows that are read now cannot be filed
under a night that had not seen them. It can stay like that.

## The data

### stock-differs-from-ax

*Critical.* The stock restored from movements is not the balance in `INVENTSUM`.

- **It means** that one of the two is wrong, or that a kind of movement is counted twice or not at
  all. A planner would see stock that is not there, and out-of-stock days would be wrong.
- **Check** `axd explain STORE ITEM DAY` for a series from the sample and compare it with the
  transactions of the item in AX. Its last line has both balances, and a till sale says so when AX's
  ledger has another number for its statement. One item in one place is a document. Many items in
  one store are a statement or a count. Everything everywhere is our reading: look for a new movement
  code. A sale in AX that `axd explain` does not have can be an order that AX deleted on the day it came
  ([ax-assumptions.md](ax-assumptions.md), *Sales*).
- **Fix** a drifted balance in AX with its consistency check for inventory (Organization
  administration, Periodic, Database), which recalculates it. A wrong document is reversed in AX. A
  mistake in how we read is a change to `int_movement_versions`, with a unit test of the case.
- **It worked** when the next build closes the incident.

### tills-differ-from-ledger

*Critical.* A posted statement or a web order has other units in the ledger than at the till.

- **It means** most often that a statement was posted twice, or that lines were added to it after
  it was posted. Sales are counted from the tills, so they are right; the stock is not.
- **Check** the statement number in the sample in AX: how many sales orders did it make, and when?
- **Fix** it in AX by reversing the extra order. Both the posting and its reversal stay in the
  ledger and cancel out here.
- **It worked** when this incident and usually a *stock-differs-from-ax* close together.

### unknown-code

*Critical.* A movement, a receipt or a sales order has a code that the seeds do not explain.

- **It means** that the chain has started something new in AX (production, kits, projects). A
  movement counts in the stock, because goods did move, and a receipt or an order counts as a sale,
  but nobody has said what it is.
- **Check** the document in the sample with the people who use that part of AX. Is it a sale, does
  the item leave for good, can it be sold in the meantime?
- **Fix**: add the code with its source to the file in `warehouse/seeds` that has the others of its
  kind: `movement_types.csv`, `stock_statuses.csv`, `till_statuses.csv` or `sales_order_types.csv`.
  If a movement of a new type is a sale, `int_movement_versions` and `int_sale_versions` need a rule
  and a unit test.
- **It worked** when `axd night --job nightly` closes the incident. No history is lost: the
  warehouse is made from the lake each time, so the past gets the new meaning too.

### unknown-place-or-item

*Critical.* A movement or a sale names a store or an item that is not in the master data.

- **It means** that a table was landed incompletely, or that the store or the item had been deleted in AX
  before the first landing. One that is deleted later is remembered.
- **Check** whether `RETAILCHANNELTABLE`, `INVENTDIM` or `INVENTTABLE` has the row in AX now, and
  `axd verify` for a damaged file in the lake.
- **Fix**: a row that is there now comes with the next landing. What was deleted earlier has to be
  restored in AX, since its history still refers to it.

### impossible-date

*Warning*, and *critical* from 500 rows. A receipt, a statement or a movement came in the last two weeks
with a day that cannot be true: after the landing that saw it, or more than half a year before.

- **It means** that a till has lost its clock (2000-01-01), or that somebody mistyped a date. These rows
  count on the day before they were first known, which for a till is the right day. Hundreds of them at
  once are something else: old documents that somebody brought into AX, and they would count as
  yesterday's.
- **Check** `stated_on` and `counted_on` in the sample, and in AX who posted it.
- **Fix** the till's clock today. A document with a wrong date is reversed in AX and posted again. When
  the dates are right and the documents old, raise `longest_believable_delay_days` in
  `warehouse/dbt_project.yml` above their age and build again: the whole past is made anew with it.
- **It worked** when no new rows come. Those that are there are named for two weeks.

### fractional-quantity

*Critical.* A quantity is not a whole number.

- **It means** an item sold by the metre or in packs, or a mistake in a document. The platform
  counts pieces and rounds, so the units of this item are wrong.
- **Fix** the document in AX if it is a mistake. Otherwise the item needs a unit of its own, which
  this version does not have: leave the item out of the assortment feed until it does.

### negative-stock

*Warning.* The restored stock of a series is below zero on some of the last seven days.

- **It means** that something was sold which AX never received: a delivery that is not posted yet, a
  transfer to the wrong store, a till that scanned the wrong item. Such a day counts as in stock,
  because something was sold.
- **Check** `axd explain STORE ITEM DAY`. A receipt that comes a day or two later is normal.
- **Fix** what is older than a few days with the store: a count puts it right.

### store-did-not-report

*Warning.* The tills of a store have not been heard from for a business day.

- **It means** that sales of that day are unknown, not zero. The day is marked *not reported* and
  left out of features and outcomes, so no forecast learns that nobody came.
- **Check** whether the store was closed, or its till server has no connection.
- **Fix** the connection. The receipts come with their own date and fill the day in. A day on which the
  store was closed is named for two weeks. For a store that has closed for good, end its assortment.

### ax-stands-still

*Critical.* No till of any store has been heard from for two days or more.

- **It means** that what is read is a copy of AX that nobody writes to any more: a replica that has
  stopped, a test database that was restored once. Or no till can reach the headquarters, or the clock
  of this machine is ahead. Each landing succeeds, and a forecast would be made for days nobody knows
  anything about.
- **Check** the date in the message against the calendar, then `AXD_AX_SERVER` and `AXD_AX_DATABASE`,
  then the newest receipt in AX.
- **Fix** the cause. The next landing takes everything that was missed, under the days it happened on.

### statement-not-posted

*Warning.* A statement is open for more than three days.

- **It means** that AX still counts goods that were sold, and orders too little for the store. The
  stock here is right: it takes the sale from the till.
- **Fix**: the back office posts the statement, or says what blocks it.

### posted-rows-gone

*Warning.* Posted receipts, statements or movements are no longer in AX.

- **It means** most often that old papers were archived. What was posted did happen, so these rows still
  count here, and no number changes. The incident ends after two weeks.
- **Check** the days in the sample against what was archived. If nobody archived anything, or the days are
  recent, somebody has deleted posted papers, and the people who answer for the books want to know.
- **Fix** nothing after an archive: `axd incidents acknowledge NUMBER --note "archived 2024"`. From then on
  the lake holds the only copy that the platform can read, so look after its backup.
- When *stock-differs-from-ax* is open for the same items, AX's balance went down with the rows: they were
  taken back by deleting them, which AX itself never does. Have them restored and reversed there.

### unknown-shipment

*Warning*. The carrier speaks of a shipment that belongs to no purchase order in AX, or gives it a
date that is a year away.

- **It means** that the arrival of these goods is shown as the supplier promised it, whatever the
  carrier knows.
- **Check** the order number and the item code in the sample. Did the carrier add a prefix, or is the
  order for another company? A date of 1970 or 9999 stands for one that is not known.
- **Fix** it with the carrier. The next change of the shipment brings it right. A shipment that has
  not changed for two weeks is no longer named.

### unusual-volume

*Warning.* Yesterday's units per store are under 40% or over 250% of the same weekday lately.

- **It means** a holiday, a promotion, a price mistake, or half a landing. Black Friday is fine.
- **Check** `axd status` and the rows of the last landing in Dagster first, then the calendar.
- **Fix** nothing if the day was special. A price mistake goes to commerce the same hour.

### assortment-vanished

*Critical.* More than a tenth of what the stores should carry was gone from one night to the next, and
not because its last day had come.

- **It means** most often that AX was writing its assortment tables anew while they were read. What is
  missing would get no features and no forecast this week.
- **Check** `RETAILASSORTMENTLOOKUP` and `RETAILASSORTMENTLOOKUPCHANNELGROUP` in AX now. If the rows are
  back, it was the moment of the landing. If not, ask commerce who deleted an assortment.
- **Fix**: read the night again. Delete its folder under `data/lake/ax` and run `axd night`: nothing is
  lost, because the landing goes on from the night before. If the assortment was really given up, close
  the incident with `axd incidents resolve NUMBER --note "..."` and run `axd night --job publish`.
- **It worked** when the next build closes the incident. Move the batch job in AX, or the landing, so
  that they do not meet.

### sold-but-not-listed

*Warning.* A store sold an item that its assortment does not have.

- **It means** that the assortment in AX is behind the store. The forecast covers what is listed,
  so this item is not planned for.
- **Fix** the assortment with commerce, or accept it for goods that are being sold off.

## The models

### model-failed

*Critical.* A dbt model could not be built, or one of its unit tests failed.

- **It means** that the tables from the night before are still there, and nothing newer.
- **Check** the message in `axd incidents show NUMBER` and the log it was printed with. After a
  change to the project it is the change. Without one, a source has values it never had.
- **Fix** the model, or go back to the last commit. Run `axd night --job nightly`.

### model-rule-broken

*Critical.* A model breaks a promise about itself: its grain, a column that is never empty, a value
that is not in the list.

- **It means** that whoever joins the model would count rows twice, or miss some.
- **Check** the rows in `main_checks`. Two rows for one key usually come from a join that matches
  more than once since a source changed.
- **Fix** the model, not the test. The grain is what others rely on.

## The steps of a night

### ax-not-landed

*Critical.* AX could not be read.

- **It means** that everything is as of the last landing. Nothing is lost: SQL Server keeps the
  changes for the days its change tracking is set to, and the next landing takes them all.
- **Check** the message. *Cannot connect* is the network, the server or the password. *AX is not as
  contracts/ax.toml says* names the table or column that has changed in AX. *Change tracking is off* is a
  setting of the database, see `ax-assumptions.md`. *Modified by a DDL statement* and *query timeout
  expired* are maintenance in AX at the same time, usually of an index: try again when it is over, and
  have the two at different hours. *Is before the last landed one* is a night that was landed while this
  machine's clock was ahead: set the clock, and delete the folder of that night in `lake/ax` and in
  `lake/carrier`. *Not a readable manifest* and *exists already* mean that the folder of the last night is
  damaged: delete it, and what it held is read again. *Another process is at work in* means that a build
  has been reading the lake for an hour, which it never needs: look at what holds it up.
- **A *BucketError*** is not about AX: the bucket of the lake does not answer. *Default credentials* and
  *Reauthentication* mean `gcloud auth application-default login`. *403* means that a right is gone, and
  `terraform -chdir=infra plan` shows which, or that it is only minutes old. *Has other nights than*, and what
  else is different when a night has to be deleted in a bucket, is in
  [google-cloud.md](google-cloud.md#good-to-know).
- **Fix** it and run `axd night`. Dagster has tried three times by itself, over eight minutes.
- **If it takes longer than the retention**, the next landing reads the tables whole and says so
  in the manifest. That is slower and just as right, except that deletions carry the date of that
  landing.

### carrier-down

*Warning*, or *critical* on the very first landing. The carrier's API does not answer.

- **It means** that expected arrivals are as of the last answer. No feature is made from them, so
  the night goes on.
- **Fix**: nothing for a day. After that, ask the carrier. The next landing brings what changed
  meanwhile.
- **A *BucketError*** is not about the carrier, and with it the night does not go on. See *ax-not-landed*.

### lake-damaged

*Critical.* A landed file is missing or is not what was written, or a whole night is gone.

- **It means** that the disk has failed or that somebody has worked in `data/lake`. Such a file can often
  still be read and gives other numbers, so nothing was built from it. The warehouse is that of the night
  before.
- **Check** `axd verify` for every file it is about. If the disk is failing, copy `data/` to another one
  before anything else.
- **With the lake in a bucket**, `data/lake` is a copy: delete the folder of that night, run `axd night`, and
  it is fetched again. A *BucketError* only means that the two could not be compared, see *ax-not-landed*.
  *Missing or changed in gs://* is about the bucket itself. For a week
  `gcloud storage restore gs://BUCKET/NAME` brings back what was deleted. After that, copy the file from
  `data/lake` of any computer to the name in the message.
- **Fix** it from the backup: delete the folder of that night and copy it from there. A landed folder never
  changes, so any copy of it will do. A folder that is only called like a night, such as a copy somebody
  made beside it, has to go elsewhere: its rows would be there twice.
- **Without a backup**, delete the folder of the damaged night, and that of last night too, and run `axd
  night`. Because a night is gone, everything is read whole from AX again. Stock and sales are then right,
  but what was known between the lost night and today is known from today only. If that changes a
  published snapshot, the next Monday refuses to publish, and the dataset goes on as a new version
  (`changing-models.md`).
- **It worked** when the next build closes the incident.

### warehouse-not-built

*Critical.* dbt stopped before it got to the models, or a build did not come to its end.

- **It means** that the tables may be of two nights. `axd status` says *not to its end*, and nothing is
  published from them.
- **Check** the log printed with the failure. *Another process is at work in* means that a second
  build has waited for the first for an hour. *Could not set lock on file* means that a program has had
  the warehouse open for more than half a minute: close it. *MB are free in* means that the disk has no
  room for the new tables beside the old ones. *Not a valid DuckDB database file* means that the file is
  damaged: delete it. After a power cut there is no log and nothing to look for.
- **If the message names BigQuery**, the tables of the last build are still there. *Default credentials* and
  *Reauthentication* mean `gcloud auth application-default login`. *403* means that a right is gone, and
  `terraform -chdir=infra plan` shows which, or that it is only minutes old. *A build would read up to* means
  that the queries would cost more than `AXD_BIGQUERY_MAX_GB` allows, and none was run: raise it if the chain
  has grown, and look for the model that was changed last if it has not. *QueryUsagePerDay* means that all
  queries of this day together have read what Terraform allows. That ends at ten in the morning in Kyiv,
  midnight in California. *Built from another data folder* is in [bigquery.md](bigquery.md#good-to-know).
- **Fix** the cause and run `axd night`. `data/warehouse.duckdb` may be deleted at any time, because it
  is made from the lake.

### dataset-not-published

*Critical.* The dataset for data science could not be published.

- **It means** that data science still has last week's, which stays as it was.
- **Check** the message:
  - *nothing is published while critical incidents are open*: work on those first.
  - *published snapshots would change*: the features of an earlier week came out different from what
    a model was trained on. Usually somebody edited a feature model. Undo it, or publish a new
    version of the contract (see `changing-models.md`).
  - *there is no snapshot yet*: the first one needs a year of history behind it.
  - *not a readable manifest*, *is not the file that was published*: a published folder is damaged. See
    [below](#the-files-in-data).
- **Fix** it and run `axd night --job publish`.

### model-not-trained

*Warning.* No model could be trained.

- **It means** that the forecast is made with the model that was in use before, or with the
  planner's rule.
- **Check** the message, and whether the MLflow server answers. Too little history is no failure:
  the planner's rule is used, and the run in Dagster says why.
- **Fix** it and run `axd night --job publish`.

### forecast-not-published

*Critical for data science only.* The forecast of the week is missing.

- **It means** that planners still see last week's. It covers 52 weeks, so they can work with it.
- **Check** the message.
  - *MLflow:* means that nobody can say which model is in use. A forecast cannot be replaced once it is
    published, so none is made without knowing. *Table … already exists* is a tracking server that was
    cut off in its first seconds, while it made its file: remove that file, nothing is in it yet.
  - *The model was trained on other features* means that the code has changed since: `axd night --job
    monday` trains again, `axd model rule` does without a model.
- **Fix** it and run `axd night --job publish`.

## The files in `data/`

What a message names as damaged or *cannot be used* is one of these. After any change here run `axd
night`, which makes the tables anew and checks all of them.

| In `data/` | Delete it? | Because |
| ---------- | ---------- | ------- |
| `lake/` | never, unless `AXD_LAKE` names a bucket | AX cannot say again what it knew then. With a bucket this is a copy, and the next night fetches it. See *lake-damaged* |
| `published/` | never | models were trained on it. A damaged folder comes from the backup; the newest one may be deleted, and `axd night --job publish` makes it again |
| `incidents.db` | if there is no backup | the history of troubles is lost. What is wrong now is found again, and nothing is published before |
| `mlflow/` | if there is no backup | the runs and models are lost. The planner's rule makes the forecast until the next training is better |
| `dagster/` | yes, with Dagster stopped | only the history of runs is lost. It grows by 0.6 MB a night, and nothing clears it away |
| `name-in-bigquery` | never while the tables are in BigQuery | they belong to the folder with this name, and to no other |
| `warehouse.duckdb`, `dbt/`, `logs/` | yes | the next night makes them again |

## A model that forecasts badly

Not an incident, because no check can know. When planners say so, compare the runs in MLflow, then
go back with `axd model use VERSION`, or do without a model with `axd model rule`. Your choice stands
whatever later trainings say, until `axd model auto`.

A published forecast does not change, so the choice shows from the next Monday on. Until then
planners can work with last week's, which covers this week too.
