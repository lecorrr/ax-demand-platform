# The warehouse in BigQuery

DuckDB makes the tables of a hundred stores in one minute, on one computer and for nothing, and it stays the
default. BigQuery is for a chain that has outgrown one computer, or for a company whose analysts work there.
With `AXD_WAREHOUSE=bigquery` the same dbt project makes and checks its tables in BigQuery, out of the
[lake in Cloud Storage](google-cloud.md). The rest of a night stays as it is: the incidents, the published
files, the forecast.

## What a night does there

1. **Whose tables are these?** A table named `built_from` belongs to the data folder that came first. Any
   other is refused, because what is known to be wrong with the tables is in the incident book of that one.
2. **The landed files go in**, all of them again, each table in one job that replaces it whole or not at all.
   Then BigQuery has to have as many rows as were landed. It has called a load a success although one of the
   files was not there.
3. **What will it cost?** A dry run prices every query. If together they would read more than
   `AXD_BIGQUERY_MAX_GB`, none of them is run.
4. **dbt makes the tables and checks them**, as in DuckDB. A critical check that fails opens an incident, and
   nothing is published.

On a Monday the features are fetched and published as files, and nobody who reads those can tell where they
were made. [Decision 12](decisions/0012-bigquery-reads-the-whole-lake-every-night.md) has the reasons.

## What it costs

Loading files, dry runs and handing out whole tables are free. What a query reads is paid, at 10 MB for each
table at least: [the first TiB of a month is free, and another one is 6.25 dollars](https://cloud.google.com/bigquery/pricing).
For the chain of `make demo` a night comes to 4.2 GB at most, say Google's dry runs, so a month of nights takes
less than an eighth of what is free. The tables themselves are 0.7 GB, and 10 are free.

`axd night` asks Google what it has billed for the build, checks included, and `axd status` repeats it. Three
limits hold whatever goes wrong:

| Of | Set by | When it is reached |
| -- | ------ | ------------------ |
| one query | `AXD_BIGQUERY_MAX_GB`, 10 | BigQuery refuses it before it runs |
| all queries of a build | the same | `axd` refuses the build before its first query |
| all queries of a day in the project, those of a person included | `query_gb_a_day` in Terraform, 50 | BigQuery refuses every further one until midnight in California. A day costs 30 cents at most |

## Are they the same tables?

```bash
uv run axd compare
```

This makes the same nights in DuckDB too and sets every row of every table beside BigQuery's. It says of each
table whether it is the same, shows a few of the rows if it is not, and then ends with 1. It costs nothing, but
every row comes over the network: 5.4 million for the chain of `make demo`. The one view is left out. Its rows
would be 12.9 million more, and what it says is in the tables that are made of it.

## What has been tried

| What | Where |
| ---- | ----- |
| Every model and every check compiles to BigQuery's SQL | in every run of the tests, without a connection |
| Google's own library: files go in whole or not at all, queries are priced, rows come out as they went in | in CI, against a stand-in |
| A night after a week with seven kinds of trouble: the same checks fail as in DuckDB, the same four incidents open, and every row of every table is the same | in CI, against the stand-in, with 3 stores and 9 items |
| The same queries on [the engine that Google publishes](https://github.com/google/googlesql) for its SQL: every row of every table is the same as in DuckDB, every check finds the same, and the unit tests pass | by hand, for 0.2.0a5: 24 chains, most of them in some trouble, with 1.3 million rows |
| BigQuery itself | on 31 December 2026, with the chain of `make demo`: a first night, and a Monday with its forecast over the tables of that night. `axd compare` found every row as in DuckDB, 18.3 million in 37 tables and the view. Two days before, dry runs had refused seven of the 111 queries, because they cast to `numeric(18, 2)`; that was mended in 0.2.0a5 |

The stand-in is [an emulator](https://github.com/goccy/bigquery-emulator) that reads SQL with the parser
Google publishes and works it out in SQLite. It cannot load Parquet, knows no price and cannot negate a
column, so [a server of our own](../tests/bigquery_stand_in.py) in front of it does what Google's
documentation says, and refuses what BigQuery has refused. A file that is not there it passes over in silence:
BigQuery refused such a list twice, and took it the third time. The emulator cannot replace a table that is
there either, so its nights begin with empty datasets. Neither can show how long a query takes, or what
BigQuery refuses though the parser would let it through. The tests look for four such things in every query: a
cast to a type that says how many digits it has, an outer join with nothing that is equal on both sides, a join
that asks a third table for its condition, and CTEs that build on each other until one query reads tables a
hundred times. And `make check-cloud` asks BigQuery itself: a dry run for every table of a night, out of tables
without rows.

## What the models have to know of it

Nothing. Dates, weeks, time zones, series of days and the layout of the daily tables are written differently
for the two, and all of it is in [`dialect.sql`](../warehouse/macros/dialect.sql). The models call its macros.
Three rules keep their rows the same:

- **Rounding is written out**, and not left to the type of a column. The two round an exact half differently
  otherwise.
- **A code loses the spaces after it, and nothing else.** That is how AX compares codes. Told only to trim,
  BigQuery takes off tabs and line breaks too, and DuckDB leaves them.
- **An amount that is divided is rounded in whole kopecks.** DuckDB divides in binary fractions. There half a
  kopeck is exact as 0.5 and not as 0.005, and of 3.5 million made-up amounts one in twenty-five came out a
  kopeck off.

The daily tables are in partitions by month and sorted by place and item. By day would be the obvious choice,
but BigQuery lets [one query fill 4,000 partitions](https://cloud.google.com/bigquery/quotas),
which is eleven years of days, and there are chains that have had AX for longer.

## Good to know

**One data folder for one set of datasets.** *Built from another data folder* means that the tables were made
by another computer, or by another chain on this one. Give this one its own `AXD_BIGQUERY_DATASET`, with
datasets to match, or delete the table `built_from` if the other folder is gone. A folder that was copied has
the same name as the first, so let only one of the two run nights.

**Back to DuckDB.** Take `AXD_WAREHOUSE` out of `.env` and run `axd night`, which builds the last night there.
Until it has, nothing is published. The incident book goes on: it is the same one for both.

**A model that has got a new column** has no price until it was built once, since the tables of last night do
not have that column. `axd night` says how many queries went without one. The limit of a single query holds for
them too.

**Whoever looks at the tables** in Google's console asks in the same project, so their queries count for the
same day.

**Every table is made anew every night.** That is simple, and for a chain of this size it costs nothing. One of a
thousand stores would want the versions of days and the features to take only what the night has brought. That
is the next step here, together with a proof that many such nights come out like one that starts from nothing.
