# The dataset for data science

What data engineering promises to whoever trains a demand forecast. The columns, their types and
their meaning are in the [catalogue](catalogue.md), written from the same files the tables are built
from.

## What is published and when

Every Monday, after the landing at 05:00 in Kyiv, a folder with five tables appears:

```
data/published/forecast_dataset/v1/2026-11-09/
    demand_features.parquet   what was known about each listed series on each past Monday
    demand_season.parquet     how each category sold through the year before each of them
    promotion_plan.parquet    the promotions that were planned on each of them
    demand_targets.parquet    what each series then sold per week, and how many days it could
    calendar_weeks.parquet    Black Friday and the December gift season, years ahead
    manifest.json             rows, columns, the hash of each file, and what it was made from
```

A series is one item in one store. Snapshots (`as_of`) are the first Monday of each month before the
platform's first landing, and every Monday since.

If critical incidents are open, nothing is published that morning, and the folder of the week before
stays the newest one. `axd status` says so.

## What is promised

- **Nothing in a row of features was learnt after its `as_of`**: not a late receipt, not a cancelled
  order, not a promotion entered later. A test rebuilds old snapshots after weeks of later changes and
  compares them. Another one changes the future and expects the same features.
- **A folder never changes.** Train on it, write its hash (`dataset_digest`) into the run, and the run
  can be repeated. If a snapshot of an earlier folder would come out different, the new one is not
  published, and the owner is told why.
- **New columns may come at any time.** A column that disappears, changes its type or its meaning comes
  with a new version (`v2`), published beside the old one until nobody reads that any more.

## How to use it

Join features and outcomes yourself; how many weeks lie between them is the modelling decision:

```sql
select
    f.as_of, f.location_id, f.item_id, f.units_13w, f.available_days_13w, p.promotion_days,
    t.week_start, t.weekly_units_sold, t.available_days
from 'demand_features.parquet' as f
inner join 'demand_targets.parquet' as t
    on t.location_id = f.location_id and t.item_id = f.item_id
    and t.week_start >= f.as_of and t.week_start < f.as_of + 28
left join 'promotion_plan.parquet' as p
    on p.as_of = f.as_of and p.item_id = f.item_id and p.week_start = t.week_start
where t.settled_on <= date '2026-09-07'  -- the day the training pretends to be
```

- **Divide by days available, not by days.** `units_13w / available_days_13w` is a rate.
  `units_13w / 91` is a rate times the share of days with stock.
- **Judge on available days too.** A week with `available_days = 2` says little about a forecast for
  seven.
- **In a backtest, use `settled_on`.** Outcomes are as known last night. A week that was corrected in
  October was not yet known like this in September.
- **Split by time.** The same week of the same item in two stores is not independent.

## What is deliberately not in it

| Not there | Why |
| --------- | --- |
| The date an item will be withdrawn | AX has it, but not since when it was known. As a feature it would tell the model that the item stops selling |
| Expected arrivals | The carrier's API answers with the present date only. There is a record of changes since the first landing; once it is a year long it can become a feature |
| Lost sales | They cannot be observed. `estimated_missed_units` in `fct_stockout` is a rate times days, made for people and not as something to train on |
| Weather, competitors' prices | No source yet. Each would come as in [changing-models.md](changing-models.md), with the date a value was known |

## What to know about it

- **`is_recorded = false`** marks snapshots from before the first landing. What was known then is worked
  out from the dates AX keeps on its rows. It is right except for documents that were posted late or
  corrected by hand, which look as if they had been known at once.
- **Goods that are gone while AX still counts them** (theft, breakage) look like stock that nobody buys.
  See [what-the-data-shows.md](what-the-data-shows.md).
- **Days sold out** (`sold_out_days`) count as available, although customers who came later found
  nothing.

Questions and wishes go to the owner in the catalogue. A new feature is agreed on in five points: what
it means, its grain, the moment it is known, how far back it exists, and who will notice when it is
wrong.
