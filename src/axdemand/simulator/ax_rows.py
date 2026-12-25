"""What happened in the chain, as the rows Dynamics AX would hold about it."""

from datetime import date
from importlib.resources import files

import duckdb
import numpy as np
import pyarrow as pa

from axdemand.contracts import ax_tables
from axdemand.errors import SimulationError
from axdemand.simulator.chain import CATEGORIES, Chain
from axdemand.simulator.days import Log

MEMORY = "4GB"
# In this order: each uses what the ones before it have made.
SCRIPTS = ("ax_ledger.sql", "ax_sales.sql", "ax_masters.sql")

# The columns of each kind of event, so that a kind nothing happened of is still a table.
EVENT_COLUMNS = {
    "opening": ("store", "item", "units"),
    "till_sale": ("day", "store", "item", "units"),
    "return": ("day", "store", "item", "units"),
    "returns_cleared": ("day", "store", "item", "units"),
    "store_day": ("day", "store", "tills_late", "statement_late"),
    "web_order": ("day", "store", "item", "wait", "cancelled"),
    "transfer": ("day", "store", "item", "units", "arrives", "paper", "late"),
    "purchase": (
        "day", "item", "units", "promised", "arrives", "delay_told", "imported", "invoiced_after",
    ),
    "count": ("day", "store", "item", "units", "late"),
}  # fmt: skip


def _chain_tables(chain: Chain) -> dict[str, pa.Table]:
    stores, items, promotions = chain.stores, chain.items, chain.promotions
    quarters, item_count = chain.price_steps.shape
    return {
        "stores": pa.table(
            {
                "store": np.arange(len(stores.codes)),
                "code": list(stores.codes),
                "till_number": list(stores.numbers),
                "opened": stores.opened,
                "range_width": stores.range_width,
            }
        ),
        "items": pa.table(
            {
                "item": np.arange(len(items.codes)),
                "code": list(items.codes),
                "category": [CATEGORIES[index].code for index in items.category],
                "launched": items.launched,
                "ended": items.ended,
                "tier": items.tier,
            }
        ),
        "prices": pa.table(
            {
                "quarter": np.repeat(np.arange(quarters), item_count),
                "item": np.tile(np.arange(item_count), quarters),
                "price": chain.price_steps.ravel(),
            }
        ),
        "promotions": pa.table(
            {
                "item": promotions.item,
                "first_day": promotions.first_day,
                "last_day": promotions.last_day,
                "percent": promotions.percent,
                "entered": promotions.entered,
            }
        ),
    }


def write_journal(connection: duckdb.DuckDBPyConnection, chain: Chain, log: Log) -> None:
    """Create the journal tables, one per AX table, in an empty DuckDB database."""
    size = chain.size
    # Beyond this DuckDB goes on in files beside the journal.
    connection.execute(f"set memory_limit = '{MEMORY}'")
    settings = {
        "opens": size.opens,
        "go_live": size.go_live,
        "day_count": size.day_count,
        "nights": (size.ends - size.go_live).days + 1,
    }
    for name, value in settings.items():
        connection.execute(f"set variable {name} = $value", {"value": value})
    for name, table in _chain_tables(chain).items():
        _take_in(connection, name, table, "*")
    for kind, columns in EVENT_COLUMNS.items():
        events = log.take(kind)
        nothing = np.zeros(0, dtype=np.int32)
        table = pa.table({name: events.get(name, nothing) for name in columns})
        wide = ", ".join(f"cast({name} as bigint) as {name}" for name in columns)
        _take_in(connection, f"ev_{kind}", table, wide)
    for script in SCRIPTS:
        connection.execute(files(__package__).joinpath(script).read_text(encoding="utf-8"))
    require_fitting(connection)


def _take_in(
    connection: duckdb.DuckDBPyConnection, name: str, table: pa.Table, columns: str
) -> None:
    connection.register("incoming", table)
    # The names are our own.
    connection.execute(f"create temp table {name} as select {columns} from incoming")  # noqa: S608
    connection.unregister("incoming")


def require_fitting(journal: duckdb.DuckDBPyConnection, since: date = date.min) -> None:
    """Raise when a text that came on these nights is longer than its column in AX.

    SQL Server refuses such a row. The journal would take it, and show what AX can never hold.
    """
    for table in ax_tables().values():
        limits = {
            column.name: column.max_length
            for column in table.columns
            if column.max_length is not None and column.name != "DATAAREAID"
        }
        if not limits:
            continue
        longest = ", ".join(f"arg_max({name}, length({name}))" for name in limits)
        found = journal.execute(
            f"select {longest} from j_{table.name} where night >= ?",  # noqa: S608
            [since],
        ).fetchall()
        for (name, limit), text in zip(limits.items(), found[0], strict=True):
            if text is not None and len(text) > limit:
                raise SimulationError(f"{table.name}.{name} holds {limit} characters, not {text!r}")
