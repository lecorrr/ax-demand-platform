# 7. A failed check becomes an incident

2026-12-24

A red test in a log says that something is wrong now. It does not say since when, whose it is, whether
somebody looks into it, or whether it is the same as last week.

**Decision.** Every check has a severity, an owner and a section in the runbook. A failure opens an
incident in a small SQLite book, later nights add to it, and the first night the check passes ends it.
While a critical incident about the data is open, neither dataset nor forecast is published. Somebody
can end one by hand with a reason. If it comes back within two weeks it refers to the one before.

All tables are made first and checked afterwards. dbt would check each table right after it is made and
leave out what depends on a failed check. One statement that is posted twice would then leave half of
the warehouse as it was the night before, and nobody could look at the day that is wrong.

**Consequences.** The tables are always those of last night, and an incident says what is wrong with
them. Data science gets last week's dataset instead of a wrong one. There are two kinds of
severity and not five: does it stop the publication or not. Nobody is woken up yet: sending an open
incident to a chat or a ticket system would read the same book and is not built.
