# Changelog

## 0.1.0 (2026-12-25)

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
