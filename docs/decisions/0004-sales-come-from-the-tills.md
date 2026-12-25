# 4. Sales come from the tills, not from the ledger

2026-12-24

A till sale reaches the inventory ledger only when somebody posts the store's statement, days later in
the worst case. Until then AX believes that the goods are still in the store. A web order is the other
way round: it is in AX at once, and the goods are taken home later.

**Decision.** Units sold and the stock both count a till sale on the day of the receipt and a web order
on the day it is placed. The rows the ledger gets for them later are left out: they are recognised by
the inventory lot, which starts with goods leaving on a sales order. A check compares both sides for
every posted statement.

**Consequences.** Yesterday is complete as soon as the tills have reported, and a statement that is
held up does not look like a day without sales. A statement that is posted twice shows as a difference
and does not double the sales. Whoever compares the restored stock with AX on screen must add the
statements that are not posted; `axd explain` does that.
