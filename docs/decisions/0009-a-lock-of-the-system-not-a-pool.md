# 9. Locks of the operating system, and a mark on a finished build

2026-12-24

A night can be started by the schedule and by hand at the same time, and any process can be killed in the
middle. DuckDB lets one process write, and two landings of one night would fill the same folder. Dagster
has pools for that. In a trial a run was killed in the middle of a build: its slot in the pool stayed
taken, and the next night waited for ever.

**Decision.** Whoever lands, builds, publishes or trains holds a file lock of the kernel on the folder it
writes to. A second process waits, looks again once it is let in, and usually finds the work done.

A lock says nothing about what a killed process has left behind. Landed and published folders get their
final name when they are complete. The warehouse is one file with many tables, so a build takes away the
file `data/dbt/built` before it touches the first table and writes it after the last check. Without that
file nothing is published.

**Consequences.** Whatever ends the process, the lock is gone with it. A warehouse that is of two nights
is known to be, and the next `axd night` makes it whole. All of this works on one machine only. On
BigQuery, where several processes may write, Dagster's concurrency limits would take the place of the lock,
and the mark would be a row in a table.
