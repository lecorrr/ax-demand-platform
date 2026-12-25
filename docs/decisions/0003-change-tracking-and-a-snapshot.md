# 3. AX is read through change tracking, in one snapshot

2026-12-24

Reading the whole ledger every night is work for the database the whole company depends on, and it
grows with every year of history. The usual way out is to ask for rows with a newer
`MODIFIEDDATETIME`. In AX that loses data in silence: some tables do not have the column, a deleted row
has no time at all, and a long transaction commits rows with a time that the last read has already
passed.

**Decision.** Large tables are read through SQL Server's change tracking, which names every row that
was changed or deleted since a version of the database. All tables of a night are read in one snapshot
transaction. The version, and which history of the database it belongs to, are kept in the manifest of
the night. When SQL Server no longer has all changes since the last night, or the database was restored
from a backup, the table is read whole and the manifest says why.

Change data capture would also keep the values between two landings. It writes a copy of every change,
needs SQL Server Agent, and nobody has asked what a row was at noon.

**Consequences.** The database administrator has to switch on two settings and grant one login the
right to read (`ax-assumptions.md` has the statements). The ledger and the balance that checks it
belong to the same moment, so the check has no tolerance. What changed twice between two landings is
seen once.
