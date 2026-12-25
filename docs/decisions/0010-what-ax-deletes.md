# 10. What AX deletes can still have happened

2026-12-25

Change tracking says that a row is gone and not why. A customer changes their mind and the order line is
deleted: it was never sold. Last year's receipts are archived, or an order line is deleted because it has
been invoiced: those did happen. Read as "it never was", one archived year would take its sales back, no
balance would agree with the ledger any more, and since the rows do not return, nothing would ever be
published again.

**Decision.** What a deletion means is said for each kind of row, in staging:

| Row | When AX deletes it |
| --- | ------------------ |
| a movement, a receipt or a statement that was posted | it still counts. AX takes a posting back with another row and never by deleting one |
| the same before it was posted | it never was |
| an order line | it is closed with what the ledger delivered for it, which can be nothing |
| a line of an assortment, an offer, whether deleted or switched off | it ended on the day before |
| an order, a store, a warehouse, an item, a combination of dimensions | it is remembered as it last was |

`posted_rows_are_still_in_ax` names for two weeks what went, so that an archive is no surprise and a
deleted receipt is no secret.

**Consequences.** The past stands on rows that only the lake still has, which is one more reason to back it
up. Somebody who repairs the database with a script and deletes a posted row has not taken it back here:
the stock then differs from AX's balance, and the check names the item until the row is restored and
reversed. An order that is placed, invoiced and deleted between two landings was never seen
([ax-assumptions.md](../ax-assumptions.md) says how to rule that out).
