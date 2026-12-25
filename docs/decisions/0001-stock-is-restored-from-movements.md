# 1. Daily stock is restored from movements

2026-12-24

A forecast needs to know on which past days an item could be bought at all. AX has the balance of
now (`INVENTSUM`) and the ledger of everything that moved (`INVENTTRANS`), but not the balance of any
earlier day. Saving a copy of the balance every night would give history only from the first copy on,
and would never repair a day that is corrected later.

**Decision.** The stock of every day is the sum of all movements up to that day. The balance of AX is
landed too, but only a check reads it: what is restored must be what AX has, less the sales AX has not
heard of yet. A difference is critical and nothing is published.

**Consequences.** Years of history are there on the first night. A document that is posted late or
dated back changes the days it belongs to. The ledger has to be complete, so an unknown kind of
movement counts as moved goods and opens an incident, instead of being left out in silence. Where AX
itself is wrong, because something was stolen and nobody has counted yet, the restored stock is wrong
in the same way: see `what-the-data-shows.md`.
