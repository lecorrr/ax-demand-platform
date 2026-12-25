# What the data shows, and what it cannot

For planners, buyers and whoever decides with these numbers. No knowledge of tables is needed.

## It can tell

- **How many pieces were sold** in each store on each day, in the shop and through the web, complete
  every morning for the day before.
- **How many were there**, on any day of the past, also where a delivery was entered a week late.
- **On which days an item could not be bought**, when that began, whether it is over, and about how many
  pieces it cost, judged by how the item sells when it is there.
- **What we knew on any Monday of the past.** "Could we have seen this coming?" has an answer.
- **How far off the forecast was** in past months, for each category and each distance ahead.

## It cannot tell

- **What customers would have bought.** For an empty shelf there is an estimate and no count. It is good
  for a category or a month, and weak for one item in one store.
- **What is really on the shelf.** We know what AX knows. Something stolen, broken or put on the wrong
  shelf is in stock until somebody counts. An item that usually sells every day, is "in stock" and has
  not sold for two weeks is worth a look.
- **Why.** That sales fell in a week with a new price does not say that the price did it.
- **What a new item will do.** For its first weeks the forecast takes what its category does. Trust it
  less than the others.
- **The season of a category with a handful of items.** The forecast takes it from how the category sold
  in the same weeks last year, and one item that sold well then and is gone now looks like a season.
- **What a new store will do, in its first days.** They decide the forecast of everything it carries. After
  two ordinary days that is a fair guess, but an opening sale makes it too high until some weeks without
  one have passed.
- **Anything about a store whose tills are silent.** Those days are marked as not reported. They are not
  zero.

## Before quoting a number

| The number | Read it as |
| ---------- | ---------- |
| Units sold yesterday | complete, except for stores listed as not reported |
| Units sold this week so far | complete per day; web orders can still be cancelled |
| Stock of yesterday | right unless a document is late. About one item-day in three hundred of the last week still changes |
| Stock of last month | as right as AX itself |
| Estimated missed units | an estimate, rather too low than too high |
| Forecast for next week in one store | a rate and not a promise: 0.7 means two pieces in three weeks, and nobody can say in which |
| Forecast for next week in all stores | much steadier: chance evens out |
| Forecast for eight months ahead | the season and the level, for budgets and contracts, not for an order |

## When a number looks wrong

`axd explain STORE ITEM DAY` lists every document behind one day: opening stock, receipts, sales,
counts, and when each was known. A document entered late, a return or a store that did not report can
be seen there at once. If the list does not explain the number, send it to the owner named in the
[catalogue](catalogue.md).
