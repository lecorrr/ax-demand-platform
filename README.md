# ax-demand-platform

[![CI](https://github.com/lecorrr/ax-demand-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/lecorrr/ax-demand-platform/actions/workflows/ci.yml)

Every night it takes sales and stock movements out of Dynamics AX for a chain of electronics stores,
works out what stood on each shelf on each day, and turns that into the dataset a demand forecast is
trained and checked on: per item and store, for next week and up to a year ahead.

[Українською](README.uk.md)

**What is real here and what is invented.** The chain is invented, and there is no Dynamics AX behind
it. The SQL Server is a real one with the tables of AX 2012 R3 that the platform reads. The rows in them
come from a simulator with customers, deliveries, promotions, thieves and late paperwork.
[docs/ax-assumptions.md](docs/ax-assumptions.md) lists what is believed about AX, where each belief comes
from and a query that settles it. No row of a real company has gone through this. The invention is good
for one thing: the truth is known, so it can be measured how far the numbers are from it.

## What is in it

**The stock of every day, restored from movements.** AX keeps the balance of now and a ledger. The stock
of a day is the sum of everything that moved up to it, so a delivery that is dated back corrects the days
it belongs to. Every night the result has to equal AX's own balance, to the piece.

**Days out of stock are marked.** A day on which nothing could be bought says nothing about demand. An
empty shelf, a day without a customer and a day on which the store's tills were silent all look like
zero sales, and are three different things here.

**Everything as it was known on a given morning.** Each row has the day it is about and the night it
became known. The features for a past Monday hold nothing that was learnt later, and come out the same
whenever they are made.

**One fact, one grain, one owner.** Sales, movements, stock, stockouts, arrivals and promotions are one
model each. A second model for the same fact, a grain without a test or a model without an owner fails
`make check`. The [catalogue](docs/catalogue.md) is written from the same files.

**Checks that become incidents.** A trouble has an owner, a first night, a last night and a section of
the [runbook](docs/runbook.md). While a critical one is open nothing is published, and data science works
with the dataset of last week.

**A forecast, to prove the dataset with.** A planner's rule for every item and week, and a LightGBM
model for weeks with a promotion, which is used only if it beats four simpler ways on past Mondays. Runs
and models are kept in MLflow.

## How right it is

`make demo` invents 12 stores with 120 items and four years of trade, 1.4 million rows of AX, and lets a
week of nights pass. Beside the truth:

| Question | Answer |
| -------- | ------ |
| Is the restored stock what there was? | On all 1,174,381 item-days older than a week. Of the 7,343 of the last week, 37 wait for a document that is late |
| Is each sale on the day it was made? | All 269,764 pieces |
| Are empty shelves found? | 56,056 of 60,513 days, and none by mistake. On the other 4,457 AX still counted goods that were stolen or broken, and nobody could see that in AX |
| Do the marks help? | Against the true demand of the next 13 weeks the planner's rule is 8% too low. The same rule on the same sales without the marks is 14% too low, and for items that had run out before 27% instead of 7% |

And beside what was sold afterwards, on six Mondays of the last year, with what was known on them. The
error is the sum of the misses as a share of the units, for four weeks of one item in one store:

| Weeks 1 to 13 | All weeks | Weeks with a promotion |
| ------------- | --------- | ---------------------- |
| Rule and model | 0.367 | 0.377 |
| Planner's rule alone | 0.372 | 0.446 |
| The rate of the last quarter | 0.525 | 0.533 |
| The same week last year | 0.574 | 0.637 |

An item sells a few pieces a month in a store, so much of what is left is chance. These are numbers of
an invented chain. They show that the machinery works and that the marks matter, and not how well a real
chain could be forecast.

## How it works

```mermaid
flowchart TB
    ax[("SQL Server with AX's tables")] -- "change tracking, one snapshot" --> lake
    carrier["Carrier's API"] --> lake
    lake["Lake: one folder of Parquet per night, never changed"] --> dbt
    subgraph dbt ["dbt on DuckDB or BigQuery, made anew every night"]
        direction LR
        versions["Versions of every row: known from, known to"] --> facts["Facts: sales, stock, stockouts"]
        facts --> features["Features as of each Monday"] --> checks{"Checks"}
    end
    dbt -- "a critical check fails" --> incident["Incident: owner, runbook"]
    dbt -- "all pass, on Mondays" --> published
    subgraph published ["Published"]
        direction LR
        dataset["Dataset with a manifest, never changed"] --> training["Training and backtest, MLflow"]
        training --> forecast["Forecast: 52 weeks per item and store"]
    end
```

Dagster runs it at 05:00 in Kyiv: land and rebuild every night, publish and forecast on Mondays.
[ARCHITECTURE.md](ARCHITECTURE.md) has the modules, the words and what follows from what.

## Quick start

Needs [uv](https://docs.astral.sh/uv/); it brings Python 3.13 if the machine lacks it. LightGBM needs the
system's OpenMP library: libgomp on Linux, which comes with GCC, or `brew install libomp` on macOS.
Without Docker AX is answered out of a file, row for row as SQL Server would:

```bash
uv sync --locked
make demo     # two minutes on four cores, and from the beginning each time
make web      # Dagster on http://127.0.0.1:3000
```

### Break something

```bash
make drill    # three minutes, in a chain of its own
```

The carrier does not answer, SQL Server loses its record of changes, the power fails in the middle of a
build, a till statement is posted twice. After each the drill checks that the platform says so, publishes
nothing that is wrong and recovers, and at the end that every day of stock is what there truly was.

By hand, in the chain of `make demo`, the accounts department posts the till statement of a store twice:

```bash
uv run axd sim advance --fault double-posting
uv run axd night
```

```
nightly, night of 2026-11-10
FAILED
warehouse: axdemand.platform.ChecksFailed: critical checks failed: restored_stock_matches_ax, till_sales_match_the_ledger. See `axd incidents list`.
#2 CRITICAL restored_stock_matches_ax (demand_data), since 2026-11-10
  27 rows break this rule
  what to do: docs/runbook.md#stock-differs-from-ax
#3 CRITICAL till_sales_match_the_ledger (demand_data), since 2026-11-10
  27 rows break this rule
  what to do: docs/runbook.md#tills-differ-from-ledger
...
```

`axd incidents show 3` names the items, and one of them explains itself:

```bash
uv run axd explain S005 KIT-00120 2026-11-09
```

```
KIT-00120 in S005 on 2026-11-09: in_stock, listed
      6 at opening
     +6 transfer receipt TR-S005-261106, known since 2026-11-10
     -2 till sale ST-S005-261109, known since 2026-11-10; -4 in AX's ledger
     10 at closing
     10 last night, against 8 in AX
```

Two nights later (`uv run axd sim play --nights 2 --build-nightly`) AX has reversed the second posting,
and both incidents have ended by themselves. `axd sim advance --help` lists the other troubles, among
them a correction dated two months back, papers that go to an archive, a carrier that does not answer and a
SQL Server that has lost its record of changes.

### With a SQL Server

```bash
make up
docker compose run --rm axd night
```

This starts SQL Server 2022 with the chain in it, the carrier's API, MLflow on http://127.0.0.1:5000 and
Dagster on http://127.0.0.1:3000. Each container has a limit, and together they came to 3.7 GB of memory
at most. All ports are open to this machine only. `make down` stops it and keeps the data.

### On Google Cloud

What AX said on a past night, nobody can ask it again. With `AXD_LAKE=gs://BUCKET/PATH` the landed nights
are in Cloud Storage, `data/lake` is a copy of them, and several computers can land into one lake.

With `AXD_WAREHOUSE=bigquery` dbt makes and checks its tables in BigQuery, out of that lake. Dry runs say what a
build will read before it reads it, a build that wants too much is refused, and another limit holds for the
whole day. `axd compare` sets every row beside DuckDB's.

The Terraform in [`infra/`](infra) makes the bucket, the datasets, the limits, and two accounts that nobody has
a key for. One lands: it may add files to the lake, and can replace or delete none. The other builds, and can
only read the lake. [docs/google-cloud.md](docs/google-cloud.md) goes through it step by step, and
[docs/bigquery.md](docs/bigquery.md) says what a night in BigQuery does and costs. Both say what has met
Google's own service and what only a stand-in for it. With the stand-in, the lake takes no account:

```bash
make drill-cloud   # two minutes, in Docker
```

```
The power fails while a night is on its way to the bucket
  some of its files are there, and nobody takes them for a night ... ok
  the second computer lands it ... ok
  the first is back, and has the same ... ok
Both land the next night at the same moment
  it is there once, and both have it ... ok
Both computers are lost with their disks
  a new one fetches every night, lands the next, and builds the warehouse ... ok
  every file is as it was landed, here and in the bucket ... ok
  the stock of every day older than a week is what there was ... ok
stock: 4,363 of 4,363 item-days older than a week are right
```

### With a real AX

That has not been done. The way there is [docs/ax-assumptions.md](docs/ax-assumptions.md) with whoever
knows the installation, two settings and a login from the database administrator, and then `AXD_AX`,
`AXD_CLOCK=system` and the addresses of AX and of the carrier's API in `.env`.
[.env.example](.env.example) explains every setting.

## Checks

`make check` runs the formatter, the linter, the import rules, strict mypy and the tests, and works
without Docker: what needs a service is skipped. `make services` starts SQL Server, MLflow and stand-ins
for BigQuery and Cloud Storage, and then `make check-all` skips nothing. CI does the same, runs both drills,
tests the Terraform, starts the whole stack from the image, and looks for known vulnerabilities in what is
installed.

- The file that stands in for AX is compared with SQL Server, table by table and night by night, through
  every kind of trouble.
- Old snapshots are made again after weeks of late receipts and corrections, and must not have changed.
- A landing, a training and a day of the chain are killed after each of their calls and started again, a
  night is killed in the middle of its build, and two are started at once.
- A landing into a bucket is killed after each of its calls, and another computer lands before each of them.
  Hypothesis looks for an order of nights, deaths and lost disks that loses a change.
- A night in BigQuery's stand-in finds the same trouble as one in DuckDB, and every row of every table is the
  same.
- `make mutants` puts one mistake at a time into the landing, the lake in a bucket, the incident book, the
  carrier's client and the rules of the clock, more than eleven hundred of them, and counts how many the
  tests notice.
- Commands, links, settings and runbook sections in these pages are compared with the code.

| The tests look for | In |
| ------------------ | -- |
| SQL Server | `AXD_TEST_SQLSERVER`, `AXD_TEST_SQLSERVER_PASSWORD` |
| MLflow | `AXD_TEST_MLFLOW` |
| BigQuery's emulator | `AXD_TEST_BIGQUERY` |
| Cloud Storage's stand-in | `AXD_TEST_STORAGE` |
| Cloud Storage itself, in `make check-cloud` | `AXD_TEST_LAKE`, `AXD_TEST_LAKE_ACCOUNT` |
| BigQuery itself, likewise | `AXD_TEST_DATASET`, `AXD_TEST_DATASET_ACCOUNT` |

## Layout

```
src/axdemand/       landing, checks, publishing, forecast, Dagster, the axd command
  contracts/        what is expected of each AX table
  simulator/        the invented chain, its faults and its truth
warehouse/          the dbt project: versions, facts, features, checks
scripts/            the drill
tests/              pytest, with a chain of three stores
infra/              Terraform: the bucket of the lake, the datasets, who may do what, the limits
docs/               for whoever is on duty, plans with the numbers, trains on them or changes a model
```

| Page | For |
| ---- | --- |
| [runbook.md](docs/runbook.md) | whoever is on duty |
| [what-the-data-shows.md](docs/what-the-data-shows.md) | planners and buyers: what the numbers can and cannot tell |
| [forecast-dataset.md](docs/forecast-dataset.md) | data science: what is promised, and how to use it |
| [catalogue.md](docs/catalogue.md) | anybody who asks what a column means and whose it is |
| [changing-models.md](docs/changing-models.md) | whoever changes a model or reviews the change |
| [google-cloud.md](docs/google-cloud.md) | whoever wants the nights to outlive the computer |
| [bigquery.md](docs/bigquery.md) | whoever wants the tables in BigQuery, and asks what that costs |
| [decisions](docs/decisions) | whoever asks why |

## Roadmap

| Version | Part |
| ------- | ---- |
| 0.1 | what is above |
| 0.2 | the same on Google Cloud. Done: the lake in Cloud Storage. The warehouse in BigQuery has yet to do its first night there. Next: training on Vertex AI, then a night that runs there by itself |
| 0.3 | weather, competitors' prices and delivery dates as features, each with the date it was known |
| 0.4 | from a forecast to an order: safety stock, pack sizes, lead times |

## License

MIT. Dynamics AX, SQL Server and BigQuery are trademarks of their owners; this project has no connection
with them.
