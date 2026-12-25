# 5. A day out of stock is not a day without demand

2026-12-24

An item that is sold out sells nothing. A forecast that learns from this orders less, the item is out
of stock more often, and sales confirm the forecast.

**Decision.** Every listed item has one state per store and day. *Out of stock*: nothing at opening,
nothing came in, nothing sold, nothing at closing. *Sold out*: it ran out during the day. *Not
reported*: the tills have not been heard from. Everything else is *in stock*. Rates are units divided
by days on which the item could be bought. Days out of stock and days not reported are not in the
divisor, and neither are they outcomes a model is judged on.

**Consequences.** On the invented chain the rule's bias against true demand is about a third of what it
is without the marks, and for items that ran out before it falls from more than a third to less than a
tenth (`README.md` has the numbers). A day on which an item sold out counts in full, though customers
who came later were lost, so demand of the fastest items is still a little too low.
