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

## The one idea everything follows from

Every row carries two times: the business day it is about, and the night the platform first knew it.
"Now" is only the special case "as known last night". Daily stock, features and training rows are all
built from the same versions of rows, so a dataset as of 14 September can be made again in December and
comes out the same, late postings and deletions included.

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

## Data flow

```
Dynamics AX (SQL Server) ─ change tracking ─┐
carrier's shipments API ─ updated since ────┤
                                            ▼
lake/<source>/night=N/*.parquet + manifest.json      every row as it was read, never changed
                                            ▼
staging      versions of rows: known from, known to; AX codes become words
                                            ▼
movements    sales and stock movements, one version after the other
                                            ▼
facts        one fact, one grain, one owner
                                            ▼
features     as known on each Monday
                                            ▼  checks: a critical one that fails stops the night here
published    what data science reads: files that never change
```

## How much, how often, how fast

One company, one night a day. The stores report until midnight, a night starts at 05:00 in Kyiv, and
planners come at nine. A hundred stores, a few hundred items and four years are some twenty million
rows, and one machine makes the whole warehouse anew from them in minutes. So there is no cluster, no
incremental model, and no state that has to be repaired.
