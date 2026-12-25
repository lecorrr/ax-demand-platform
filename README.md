# ax-demand-platform

Every night it takes sales and stock movements out of Dynamics AX for a chain of electronics stores,
works out what stood on each shelf on each day, and turns that into the dataset a demand forecast is
trained and checked on: per item and store, for next week and up to a year ahead.

**What is real here and what is invented.** The chain is invented, and there is no Dynamics AX behind
it. The rows come from a simulator with customers, deliveries, promotions, thieves and late paperwork.
The invention is good for one thing: the truth is known, so it can be measured how far the numbers are
from it.

It is being built. [ARCHITECTURE.md](ARCHITECTURE.md) says what it must never do.

## Checks

`make install`, then `make check`. It needs [uv](https://docs.astral.sh/uv/), which brings Python 3.13
if the machine lacks it.

## License

MIT. Dynamics AX, SQL Server and BigQuery are trademarks of their owners; this project has no connection
with them.
