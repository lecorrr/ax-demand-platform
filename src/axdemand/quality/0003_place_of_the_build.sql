-- Where the tables of that build are. A data folder can go over from DuckDB to BigQuery and back, and
-- what the book has about the tables in one place says nothing of those in the other.
alter table finished_build add column place text not null default 'warehouse.duckdb';
