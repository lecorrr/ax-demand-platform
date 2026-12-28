# 12. BigQuery takes the whole lake every night, and names the price first

2026-12-28

The landed nights are in Cloud Storage. A chain that has outgrown one computer builds its tables where the
nights are, and so does a company whose analysts work there. Two things are different in BigQuery from a
file on a disk. It is paid by what the queries read, and nobody sees a mistake before the bill. And any
computer reaches the same tables, while what is known to be wrong with them is in the incident book of one.

**Decision.** DuckDB stays the default. With `AXD_WAREHOUSE=bigquery` the same dbt project makes its tables
in BigQuery, and a night there begins with three steps that cost nothing.

1. A table named `built_from` says whose data folder the others are built from. Whoever comes first has them,
   and a second folder is refused.
2. Every landed file is loaded again, all files of a table in one job, which replaces the table whole or not
   at all. Nothing has to remember what a table holds: it is what the lake's log says.
3. Every query of the build is priced by a dry run. If together they would read more than is allowed, none of
   them is run.

The same limit holds for each query, and a third one for all queries of a day: Terraform sets it in the
project. Whatever goes wrong costs 30 cents on the worst day, and not the 1,250 dollars of Google's own
limit.

What else was looked at:

- **External tables**, which read the files where they are. There would be nothing to load. But a dry run
  [says nothing of what they cost](https://cloud.google.com/bigquery/docs/external-tables), and a night that
  another computer lands in the middle of a build would be in some tables and not in others.
- **Loading only the new night.** Less to move, but loading is free, and after every failure somebody would
  have to find out which nights are there already, and whether they are there once.
- **Only the models that changed.** A row that is posted late changes days that are long gone, so most tables
  change every night. That is the next step for the large ones, and it needs its own proof.

**Consequences.** The two warehouses have the same rows, and `axd compare` shows it. A job may fill
[4,000 partitions](https://cloud.google.com/bigquery/quotas): for the landed tables, which have one for each
night, that is eleven years of nights, and for the daily tables it was a reason to divide them by month.
Whoever publishes or asks about one item fetches the rows that are needed, so the SQL of the readers is the
same for both.
