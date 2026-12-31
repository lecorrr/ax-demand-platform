# Changelog

## 0.2.0a7 (2026-12-31)

BigQuery called a load a success although one of its files was not there. Earlier that day it had still refused
the same list.

- Loading into BigQuery fails if the table does not have the rows of all its files then, and says how many files
  were read. No table was ever built from less than what was landed: a night looks for every file in the bucket
  before it loads, and had compared the rows afterwards.
- What comes out of BigQuery, for the published files, `axd compare` and `axd explain`, has to have as many rows
  as BigQuery says there are.

## 0.2.0a6 (2026-12-31)

BigQuery itself has done its first nights, and `axd compare` found every row there as DuckDB makes it.

- `axd night` says what Google has billed for all queries of a build. What the checks read was missing, because
  dbt reports only the last query of a check, and that one counts what the check has found. The limits had
  counted all of it.
- `axd compare` says of each table that it is the same as soon as that is known. With the demo's chain it had
  been silent for over twenty minutes. It fetches eight tables at a time now, and no longer the one view, whose
  rows are in the tables that are made of it. Ctrl+C ends it at once.
- `make down` stops the stand-ins for BigQuery and Cloud Storage too, which went on running after
  `make services`.

## 0.2.0a5 (2026-12-29)

BigQuery itself has taken the files, and said which queries of a night it would not run: seven of 111.

- Money and rates are cast to `numeric` in BigQuery. It has `numeric(18, 2)` for the columns of a table and
  not for a cast. The rounding was written out before, so no number changes, and the columns that have a
  contract still have two or four decimals there.
- dbt compares a contract with the query by casting to each of its types. Four tables would have stopped the
  first night there, although BigQuery takes their queries. Now that comparison leaves the digits out too.
- `make check-cloud` asks BigQuery whether it would make every table as dbt does, with its columns, partitions
  and order, and not only whether it would run the query.

## 0.2.0a4 (2026-12-29)

What the first run on BigQuery itself has shown. Terraform made the datasets, the accounts and the daily limit
there, and then BigQuery refused the first file of the first night.

- BigQuery takes the landed files. Beside a schema it allows no list of types for decimals, and the stand-in
  that the tests load into had insisted on both.
- A code with a space in front of it is another code, as it is for AX. A code with a tab or a line break after
  it was the same as the one without in BigQuery, and another one in DuckDB. Now both take off the spaces after
  it, and nothing else.
- `make check-cloud` also asks BigQuery about every query of a night, with dry runs, which cost nothing. It
  waits until Google knows a new right, for ten minutes at most, and no longer prints pieces of a token when
  a test fails.

## 0.2.0a3 (2026-12-28)

The second part of the way to Google Cloud. Without `AXD_WAREHOUSE` the tables are made in DuckDB, as before.

- The warehouse can be in BigQuery. A night loads the landed files out of the bucket, and dbt makes and checks
  the same tables there. Incidents, the published files and the forecast stay as they are.
- Dry runs price every query of a build before the first one runs. One limit holds for a query and for a build,
  and Terraform sets another for all queries of a day.
- `axd compare` makes the same nights in DuckDB too, and names every row that only one of the two has.
- The tables in BigQuery belong to one data folder, whose incident book knows what is wrong with them.
- Terraform makes the datasets, and an account that builds and can only read the lake. A project from before
  takes two more services and another `terraform apply`, see [docs/google-cloud.md](docs/google-cloud.md).
- `make check-cloud` asks Google itself what the tests otherwise ask a stand-in.
- The amount of a web order that came only in part is rounded exactly. Half a kopeck could go the wrong way.
- The versions of a day of stock are worked out in two steps, which BigQuery can plan. In DuckDB the rows are
  the same, and an ordinary night of the large chain takes 78 seconds instead of 95.
- `AXD_WAREHOUSE` and `AXD_BIGQUERY_...` used to be for dbt alone. Now they are settings of `axd`, and without
  `AXD_BIGQUERY_LOCATION` the region is `us-central1`, not `EU`.

## 0.2.0a2 (2026-12-28)

- The lake has met Google's own Cloud Storage: from an empty project, with the tests, the drill and the demo.
- The guide says what that first run has shown. Terraform asks for its notes in the name of the project that
  gcloud was last used with, and a billing account that nobody has linked shows only at the first bucket.
- Parquet files keep the pages they had, of version 1, which every reader knows. pyarrow 27 would have
  changed them without a word.
- pyarrow 27 and MLflow 3.19. The new MLflow moves the record of runs in `data/mlflow` over to its own
  schema when it first opens it. 0.2.0a1 and older cannot read it after that.

## 0.2.0a1 (2026-12-27)

The first part of the way to Google Cloud. Without `AXD_LAKE` the lake stays on this disk, as it was.

- The landed nights can be in Cloud Storage. A night counts from the moment its manifest takes the next
  number in a log, so it is there whole or not at all, and only once when two computers land it.
- `data/lake` is then a copy. A new computer fetches every night and goes on, and a lake from before moves
  to the bucket with the next night.
- `axd verify` and every build compare the bucket with the copy, and name what is missing or changed.
- Terraform for a private bucket, a budget, and an account that lands: it can add files and read them, and
  neither replace nor delete one. Nobody gets a key.
- `make drill-cloud`: a landing cut off on its way, two computers at once, and both lost with their disks.
- A server that does not answer is asked again in every step of the night, and not only for AX.
- If AX or the carrier answers only when the next night has begun, nothing is landed. Those rows would have
  been filed under a night that had not seen them.

## 0.1.0 (2026-12-26)

- Nightly landing of 18 tables of Dynamics AX 2012 from SQL Server, through change tracking and in one
  snapshot, and of a carrier's shipments from its API. A night is a folder of Parquet files with a manifest
  and never changes.
- The warehouse in dbt, on DuckDB: versions of every row, daily stock restored from movements, days out of
  stock, sales, arrivals and promotions, and features as they were known on each Monday. The same project
  compiles for BigQuery and makes the same rows on its emulator.
- Papers that AX archives still count, and a check names them. What AX deletes before it was posted never was.
- One fact, one grain, one owner, checked against dbt's own description of the project, and a catalogue
  written from it.
- Checks that open incidents with an owner and a section of the runbook, and end them when they pass again.
- The dataset for data science: published on Mondays, with a contract, and refused when a snapshot that was
  published before would come out different.
- A forecast 52 weeks ahead: a planner's rule, and a LightGBM model for weeks with a promotion that has to
  beat four simpler ways. Runs and models in MLflow.
- Dagster with four jobs and two schedules, and `axd`, the command line for all of it.
- An invented chain in three sizes with ten kinds of trouble, answered out of a file or by a real SQL
  Server, and `axd sim judge`, which compares the platform's numbers with the truth.
- Any process can be killed at any moment, and two can run at once: the next run finishes what was begun, and
  nothing half made is ever published. `make drill` shows it.
- Docker Compose with SQL Server, MLflow, Dagster and the carrier, and CI that runs every test against real
  services.
