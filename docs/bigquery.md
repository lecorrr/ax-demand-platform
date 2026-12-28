# The dbt project on BigQuery

`axd` and Dagster build in DuckDB, which holds a chain of this size on one machine. The dbt project
is written for BigQuery as well, because that is where a larger chain would keep it. This page says
what has been tried, how to run it and what is missing.

## What has been tried

| What | Where |
|---|---|
| Every model and every check compiles to BigQuery's SQL | in every run of the tests, without a connection |
| Every model makes the same rows as on DuckDB, value by value, and the checks find the same four troubles | [an emulator](https://github.com/goccy/bigquery-emulator), with a chain of 3 stores and 9 items after a week with six faults in it: `tests/test_cloud_warehouse.py` |
| dbt's unit tests | DuckDB only |
| BigQuery itself | never |

The emulator reads statements with the parser Google publishes, so names, types and functions are
checked as BigQuery checks them. It then works the rows out in SQLite. That says nothing about time,
cost, quotas or slots, and it is slow: it needs minutes for tables that DuckDB makes in seconds. It
cannot negate a column (`-units`), so the test writes `0 - units` for it.

To run the comparison:

```bash
make services
```

```bash
AXD_TEST_BIGQUERY=http://127.0.0.1:9050 uv run pytest tests/test_cloud_warehouse.py
```

## Running it on a real project

This has not been done, so expect to find something. First BigQuery needs the landed files. They are
Parquet, one file per table and night, and an external table reads all nights of a table where they
are:

```sql
create external table ax_raw.INVENTTRANS
options (
  format = 'PARQUET',
  uris = ['gs://your-bucket/lake/ax/night=*/INVENTTRANS.parquet'],
  -- AX's numeric(32,16) has too many decimals for NUMERIC, which is what BigQuery would choose.
  decimal_target_types = ['BIGNUMERIC']
);
```

The same goes for the other tables of `src/axdemand/contracts/ax.toml` and for `landed_tables`, all in
`ax_raw`, and for `carrier_raw.shipments`. All files of a table have the same columns until the
contract changes. Moments have no time zone in the files. The models read them as `DATETIME`, which is
what was tried, and are written to take `TIMESTAMP` too.

Then dbt, with your own login (`gcloud auth application-default login`):

```bash
AXD_WAREHOUSE=bigquery AXD_BIGQUERY_PROJECT=your-project uv run dbt build --project-dir warehouse --profiles-dir warehouse
```

| Variable | Without it |
|---|---|
| `AXD_WAREHOUSE` | `duckdb` |
| `AXD_BIGQUERY_PROJECT` | nothing works |
| `AXD_BIGQUERY_DATASET` | `axdemand`; failed checks keep their rows in `axdemand_checks` |
| `AXD_BIGQUERY_LOCATION` | `EU` |

They are for dbt when it is run by hand and are set for that one command. `axd` refuses to start with
`AXD_WAREHOUSE=bigquery`, because it would build in DuckDB all the same. The profile lets no query
read more than 100 GB.

## What differs

Dates, weeks, time zones and series of days are written differently on the two engines, and all of it
is in `warehouse/macros/dialect.sql`. The models call the macros and know no engine. Types are written
so that both read them: `bigint`, `numeric(18, 2)`. Rounding is written out and not left to the type:
a cast in DuckDB can round an exact half the other way, and one rate in a thousand differed by a unit
in the fourth decimal until it was.

## What a real move would need

- `Warehouse.read()` in `src/axdemand/warehouse.py` opens the DuckDB file. Publishing, `axd explain`
  and the samples in an incident go through it, and it would get a second version.
- The tables have no partitions, as DuckDB has none. On BigQuery `fct_stock_daily`,
  `fct_sales_daily` and `int_stock_day_versions` want one by `business_day`, and the feature tables one
  by `as_of`.
- Every table is made anew every night. DuckDB does that with the hundred stores of the large chain in
  two minutes and for nothing. BigQuery is paid by what it reads, so there `demand_features` and the
  versions of days would only add what the night has brought, and be made anew when a model changes. A
  snapshot of the past can only change then: what was known on a past night does not.
