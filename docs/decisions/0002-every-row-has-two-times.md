# 2. Every row has the day it is about and the nights it was known

2026-12-24

Receipts of a store that was offline come two days later, deliveries are dated back, web orders are
cancelled. A table that holds only the last state answers "what happened on Monday" and cannot answer
"what did we know on Tuesday morning". A model trained on the first and used in the second looks better
in its tests than it will ever be.

**Decision.** Staging keeps versions: each row says from which night (`known_from`) to which night
(`known_to`) the platform knew it. Movements, sales, listings and promotions carry both dates on.
Features as of a date use only what was known that night. The present tables are the same rows with
`known_to` still open, so there is one definition and not two.

A day of stock is restored once and not for every Monday that asks for it: `int_stock_day_versions` has
one row for each night that learnt something new of a day, and a snapshot takes the version of its
own night. The first way was the simple one, a year of days worked out again for each snapshot. On a
hundred stores it wrote 20 GB of temporary files and was not done after six minutes. This one takes six
seconds there. On the twelve stores of the demo both give the same rows in every table.

dbt's own snapshots were not used: they can only record from the day they are switched on, and they
are lost with the warehouse. Here versions are worked out from the lake, so deleting the warehouse
loses nothing.

**Consequences.** A dataset made for a past Monday comes out the same whenever it is made, and a test
compares the two. For the time before the first landing there is no record; the creation and change
times that AX keeps on its rows are used instead, and those rows are marked `is_recorded = false`. The
models are harder to read than plain ones, so what repeats is in `macros/row_versions.sql`, and unit tests
show it at work on a few rows that a person can follow. Days are kept with every version there was of
them, which is about 3% more rows.
