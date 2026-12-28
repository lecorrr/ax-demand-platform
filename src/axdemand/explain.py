"""One day of one item in one place, down to the documents: for the question "why is this 4?"."""

from collections.abc import Iterator
from datetime import date

from axdemand.errors import WarehouseError
from axdemand.warehouse import Warehouse

TABLES = (
    "fct_stock_daily", "fct_stock_movement", "stg_ax__stock_transactions", "stg_ax__sales_orders",
    "fct_stockout", "int_stock_against_ax",
)  # fmt: skip
DAY = """
    select opening_units, closing_units, availability, is_listed
    from fct_stock_daily
    where location_id = $location and item_id = $item and business_day = $day
"""
MOVEMENTS = """
    select movement_type, coalesce(document_id, '') as document, sum(units), min(first_known_on)
    from fct_stock_movement
    where location_id = $location and item_id = $item and stock_day = $day
    group by all
    order by sum(units) desc, document
"""
# What AX's ledger has taken off for each statement. It is a copy of the till sales, so the stock
# does not count it, but a wrong posting is seen by it.
POSTED = """
    select orders.statement_id, sum(ledger.units)
    from stg_ax__stock_transactions as ledger
    inner join stg_ax__sales_orders as orders on ledger.document_id = orders.sales_order_id
    where
        ledger.location_id = $location
        and ledger.item_id = $item
        and ledger.is_sale
        and ledger.is_physical
        and ledger.known_to = date '9999-12-31'
        and orders.statement_id is not null
    group by all
"""
STOCKOUT = """
    select first_day, last_day, usual_units_per_day, estimated_missed_units
    from fct_stockout
    where location_id = $location and item_id = $item and $day between first_day and last_day
"""
BALANCE = """
    select restored_units, ax_units, units_not_posted
    from int_stock_against_ax
    where location_id = $location and item_id = $item
"""


def explain_day(warehouse: Warehouse, location: str, item: str, day: date) -> Iterator[str]:
    """What there was, what moved, since when it is known, and what AX says of it."""
    series = {"location": location.upper(), "item": item.upper()}
    of_day = {**series, "day": day}
    only = {"location_id": series["location"], "item_id": series["item"]}
    with warehouse.read(*TABLES, only=only) as connection:
        found = connection.execute(DAY, of_day).fetchall()
        movements = connection.execute(MOVEMENTS, of_day).fetchall()
        posted = dict(connection.execute(POSTED, series).fetchall())
        stockout = connection.execute(STOCKOUT, of_day).fetchall()
        balance = connection.execute(BALANCE, series).fetchall()
    if not found:
        raise WarehouseError(
            f"nothing is known about {series['item']} in {series['location']} on {day}:"
            " it was neither listed there nor in stock"
        )
    opening, closing, availability, is_listed = found[0]
    listed = "listed" if is_listed else "not listed"
    yield f"{series['item']} in {series['location']} on {day}: {availability}, {listed}"
    yield f"{opening:>7} at opening"
    for movement_type, document, units, first_known in movements:
        # Landed on the next morning or later: the paper came after the goods.
        delay = (first_known - day).days - 1
        late = f", posted {delay} days late" if delay > 0 else ""
        name = f"{movement_type} {document}".strip()
        in_ledger = _in_ledger(units, posted.get(document)) if movement_type == "till sale" else ""
        yield f"{units:>+7} {name}, known since {first_known}{late}{in_ledger}"
    yield f"{closing:>7} at closing"
    for first_day, last_day, usual, missed in stockout:
        estimate = "" if usual is None else f"; it usually sells {usual:.2f} a day, so about"
        estimate += "" if missed is None else f" {missed:.1f} units were missed"
        yield f"out of stock from {first_day} to {last_day}{estimate}"
    for restored, ax, waiting in balance:
        still = f", which has yet to take off {waiting} sold" if waiting else ""
        yield f"{restored:>7} last night, against {ax} in AX{still}"


def _in_ledger(units: int, posted: int | None) -> str:
    """How AX's ledger differs from what was sold at the tills, if it does."""
    if posted is None:
        return "; not in AX's ledger yet"
    return "" if posted == units else f"; {posted} in AX's ledger"
