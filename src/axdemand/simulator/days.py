"""One business day after another: customers come, shelves empty, lorries arrive.

The simulator knows two stocks. The shelf is what is really there. The book is what AX would show
if every document were posted on time. They part when something is stolen or broken, and meet again
when the store is counted.
"""

from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np
from numpy.typing import NDArray

from axdemand.simulator.chain import CATEGORIES, Bools, Chain, Floats, Ints

# For what is kept of every day: a large chain has ninety million item-days.
SmallInts = NDArray[np.int32]

WEB_SHARE = 0.12  # of customers order on the web and collect in the store
CANCELLED_SHARE = 0.06  # of web orders are given up before they are collected
RETURNED_SHARE = 0.02  # of units sold come back to the till a week later, not fit to sell again
LOSS_PER_UNIT_DAY = 0.0006  # stolen or broken, and nobody has noticed yet
LATE_STATEMENT_SHARE = 0.05  # of store days have their statement posted days later
OFFLINE_TILL_SHARE = 0.012  # of store days reach AX a day or two late
LATE_DELIVERY_NOTE_SHARE = 0.05  # of deliveries, for each of the two ways to be late
BUSINESS_WEEK = 7
SALES_MEMORY_DAYS = 28
FURNISHING_DAYS = 14  # before a store opens, its first goods are ordered

# How a delivery to a store is written down in AX.
ON_TIME, REGISTERED_FIRST, BACKDATED = 0, 1, 2


@dataclass
class Log:
    """What happened, as columns of equal length for each kind of event."""

    columns: dict[str, dict[str, list[SmallInts]]] = field(
        default_factory=lambda: defaultdict(lambda: defaultdict(list))
    )

    def add(self, kind: str, **values: Ints | Bools | int) -> None:
        """Add events of one kind. A single number stands for all of them."""
        length = max(np.size(value) for value in values.values())
        if any(isinstance(value, np.ndarray) and value.size == 0 for value in values.values()):
            return
        for name, value in values.items():
            self.columns[kind][name].append(np.broadcast_to(value, length).astype(np.int32))

    def take(self, kind: str) -> dict[str, SmallInts]:
        """All events of a kind, one array per column. They are gone from here afterwards."""
        return {name: np.concatenate(parts) for name, parts in self.columns.pop(kind, {}).items()}


@dataclass
class Truth:
    """What really happened every day in every store with every item: days x stores x items."""

    listed: Bools
    demand: SmallInts
    sold: SmallInts
    given_up: SmallInts  # units sold on the web that day whose order was cancelled later
    shelf_open: SmallInts
    shelf_close: SmallInts
    book_close: SmallInts


@dataclass
class _State:
    """The stock right now, and what is on its way."""

    shelf: Ints
    book: Ints
    in_transit: Ints
    returned: Ints
    warehouse: Ints
    on_order: Ints
    recent_sales: Ints  # the last SALES_MEMORY_DAYS days x stores x items
    deliveries: dict[int, Ints]  # by day
    cancellations: dict[int, Ints]
    purchases: dict[int, Ints]


class ChainPlayer:
    """Plays the chain day by day and writes down the events and the truth."""

    def __init__(self, chain: Chain, seed: int) -> None:
        self.chain = chain
        self.rng = np.random.default_rng([seed, 2])
        self.log = Log()
        stores, items = chain.size.stores, chain.size.items
        shape = (chain.size.day_count, stores, items)
        self.truth = Truth(
            listed=np.zeros(shape, dtype=bool),
            **{
                name: np.zeros(shape, dtype=np.int32)
                for name in (
                    "demand",
                    "sold",
                    "given_up",
                    "shelf_open",
                    "shelf_close",
                    "book_close",
                )
            },
        )
        empty = np.zeros((stores, items), dtype=np.int64)
        self.state = _State(
            shelf=empty.copy(),
            book=empty.copy(),
            in_transit=empty.copy(),
            returned=empty.copy(),
            warehouse=np.zeros(items, dtype=np.int64),
            on_order=np.zeros(items, dtype=np.int64),
            recent_sales=np.zeros((SALES_MEMORY_DAYS, stores, items), dtype=np.int64),
            deliveries={},
            cancellations={},
            purchases={},
        )

    def play(self) -> None:
        """All days, from opening to the end."""
        self._stock_up()
        for day in range(self.chain.size.day_count):
            self._morning(day)
            self._trade(day)
            self._evening(day)

    def _stock_up(self) -> None:
        """The stock the chain starts with: two weeks of sales in stores, six in the warehouse."""
        state = self.state
        state.shelf += self._two_weeks_of_sales(0)
        state.book += state.shelf
        state.warehouse += np.ceil(self.chain.expected(0).sum(axis=0) * 42).astype(np.int64)
        store, item = np.nonzero(state.shelf)
        self.log.add("opening", store=store, item=item, units=state.shelf[store, item])
        (item,) = np.nonzero(state.warehouse)
        self.log.add("opening", store=-1, item=item, units=state.warehouse[item])

    def _two_weeks_of_sales(self, day: int) -> Ints:
        """Stores x items: what an open store has on its shelves to begin with."""
        return np.asarray(
            np.ceil(self.chain.expected(day) * 14 + self.chain.listed(day)).astype(np.int64)
        )

    def _morning(self, day: int) -> None:
        state = self.state
        arrived = state.deliveries.pop(day, None)
        if arrived is not None:
            state.shelf += arrived
            state.book += arrived
            state.in_transit -= arrived
        given_up = state.cancellations.pop(day, None)
        if given_up is not None:
            state.shelf += given_up
            state.book += given_up
        bought = state.purchases.pop(day, None)
        if bought is not None:
            state.warehouse += bought
            state.on_order -= bought

    def _trade(self, day: int) -> None:
        state, truth = self.state, self.truth
        listed = self.chain.listed(day)
        demand = self.rng.poisson(self.chain.expected(day))
        truth.listed[day], truth.demand[day], truth.shelf_open[day] = listed, demand, state.shelf

        web = np.minimum(self.rng.binomial(demand, WEB_SHARE), state.shelf)
        state.shelf -= web
        state.book -= web
        till = np.minimum(demand - web, state.shelf)
        state.shelf -= till
        state.book -= till
        truth.sold[day] = web + till
        state.recent_sales[day % SALES_MEMORY_DAYS] = web + till

        store, item = np.nonzero(till)
        self.log.add("till_sale", day=day, store=store, item=item, units=till[store, item])
        self._web_orders(day, web)
        self._returns(day)
        self._store_paperwork(day)

    def _web_orders(self, day: int, web: Ints) -> None:
        store, item = np.nonzero(web)
        # One order line per unit, as customers order them.
        repeats = web[store, item]
        store, item = np.repeat(store, repeats), np.repeat(item, repeats)
        cancelled = self.rng.random(store.size) < CANCELLED_SHARE
        wait = np.where(
            cancelled, self.rng.integers(1, 4, store.size), self.rng.integers(0, 3, store.size)
        )
        self.log.add("web_order", day=day, store=store, item=item, wait=wait, cancelled=cancelled)
        np.add.at(self.truth.given_up[day], (store[cancelled], item[cancelled]), 1)
        for days in np.unique(wait[cancelled]):
            chosen = cancelled & (wait == days)
            back = self.state.cancellations.setdefault(
                day + int(days), np.zeros_like(self.state.shelf)
            )
            np.add.at(back, (store[chosen], item[chosen]), 1)

    def _returns(self, day: int) -> None:
        """Some of last week's sales come back. They go to a bin of their own, not to the shelf."""
        if day < BUSINESS_WEEK:
            return
        sold = self.truth.sold[day - BUSINESS_WEEK]
        back = self.rng.binomial(sold, RETURNED_SHARE)
        self.state.returned += back
        store, item = np.nonzero(back)
        self.log.add("return", day=day, store=store, item=item, units=back[store, item])

    def _store_paperwork(self, day: int) -> None:
        """When each open store's tills reach AX, and when its statement is posted."""
        (store,) = np.nonzero(self.chain.stores.opened <= day)
        offline = self.rng.random(store.size) < OFFLINE_TILL_SHARE
        tills_late = np.where(offline, self.rng.integers(1, 3, store.size), 0)
        held_up = self.rng.random(store.size) < LATE_STATEMENT_SHARE
        statement_late = tills_late + np.where(held_up, self.rng.integers(1, 5, store.size), 0)
        self.log.add(
            "store_day", day=day, store=store, tills_late=tills_late, statement_late=statement_late
        )

    def _evening(self, day: int) -> None:
        state = self.state
        weekday = self.chain.day(day).weekday()
        state.shelf -= self.rng.binomial(state.shelf, LOSS_PER_UNIT_DAY)
        if weekday == 2:
            self._count(day)
        if weekday == 0:
            self._clear_returns(day)
            self._buy(day)
        self._replenish(day, weekday)
        self.truth.shelf_close[day], self.truth.book_close[day] = state.shelf, state.book

    def _count(self, day: int) -> None:
        """On Wednesdays each store counts one category. The papers follow within a few days."""
        state = self.state
        stores = np.arange(self.chain.size.stores)
        due = (day // BUSINESS_WEEK + stores)[:, None] % len(CATEGORIES)
        counted = self.chain.items.category[None, :] == due
        missing = np.where(counted, state.shelf - state.book, 0)
        state.book += missing
        store, item = np.nonzero(missing)
        late = np.repeat(
            self.rng.integers(0, 6, stores.size), np.bincount(store, minlength=stores.size)
        )
        self.log.add(
            "count", day=day, store=store, item=item, units=missing[store, item], late=late
        )

    def _clear_returns(self, day: int) -> None:
        """On Mondays the returned goods leave for the service centre."""
        store, item = np.nonzero(self.state.returned)
        units = self.state.returned[store, item]
        self.log.add("returns_cleared", day=day, store=store, item=item, units=units)
        self.state.returned[:] = 0

    def _replenish(self, day: int, weekday: int) -> None:
        """Each store orders once a week, from what it sold: also when it had nothing to sell."""
        state = self.state
        orders_today = (np.arange(self.chain.size.stores) % 5 == weekday)[:, None]
        listed = self.chain.listed(day)
        daily = state.recent_sales.sum(axis=0) / min(day + 1, SALES_MEMORY_DAYS)
        target = np.ceil(daily * 11 + 0.9 * np.sqrt(daily * 11)) + 1
        wanted = np.maximum(target.astype(np.int64) - state.book - state.in_transit, 0)
        wanted = wanted * listed * orders_today
        wanted += self._first_order(day)
        if not wanted.any():
            return
        sent = self._share(wanted)
        state.warehouse -= sent.sum(axis=0)
        state.in_transit += sent
        store, item = np.nonzero(sent)
        # A store's order travels as one lorry: shipped the next day, there in one to three more.
        journey = self.rng.integers(1, 4, self.chain.size.stores)[store]
        luck = self.rng.random(store.size)
        paper = np.select(
            [luck < LATE_DELIVERY_NOTE_SHARE, luck < 2 * LATE_DELIVERY_NOTE_SHARE],
            [REGISTERED_FIRST, BACKDATED],
            ON_TIME,
        )
        late = np.where(paper == ON_TIME, 0, self.rng.integers(1, 5, store.size))
        units = sent[store, item]
        self.log.add(
            "transfer",
            day=day,
            store=store,
            item=item,
            units=units,
            arrives=day + 1 + journey,
            paper=paper,
            late=late,
        )
        for arrival in np.unique(day + 1 + journey):
            chosen = day + 1 + journey == arrival
            load = state.deliveries.setdefault(int(arrival), np.zeros_like(state.shelf))
            np.add.at(load, (store[chosen], item[chosen]), units[chosen])

    def _first_order(self, day: int) -> Ints:
        """What a store that opens soon is to have on its shelves by then."""
        opens = day + FURNISHING_DAYS
        new = self.chain.stores.opened == opens
        if not new.any():
            return np.zeros_like(self.state.shelf)
        return np.asarray(self._two_weeks_of_sales(opens) * new[:, None])

    def _share(self, wanted: Ints) -> Ints:
        """Give stores what the warehouse has, first come first served in a random order."""
        order = self.rng.permutation(wanted.shape[0])
        queue = wanted[order]
        ahead = np.cumsum(queue, axis=0) - queue
        given = np.zeros_like(wanted)
        given[order] = np.clip(self.state.warehouse[None, :] - ahead, 0, queue)
        return given

    def _buy(self, day: int) -> None:
        """On Mondays the buyers order for the warehouse, from a plan that is never quite right."""
        chain, state = self.chain, self.state
        lead = np.where(
            chain.items.imported,
            self.rng.integers(21, 46, chain.size.items),
            self.rng.integers(4, 9, chain.size.items),
        )
        plan = self._planned_sales(day, lead + 28)
        plan = plan * self.rng.lognormal(-0.1, 0.35, chain.size.items)
        position = state.warehouse + state.on_order
        units = np.where(position < 0.6 * plan, np.ceil(plan - position), 0).astype(np.int64)
        (item,) = np.nonzero(units)
        delayed = chain.items.imported[item] & (self.rng.random(item.size) < 0.25)
        delay = np.where(delayed, self.rng.integers(5, 22, item.size), 0)
        # The carrier says so somewhere between the order and the promised day.
        told = np.where(delayed, self.rng.uniform(0.3, 0.95, item.size) * lead[item], 0)
        self.log.add(
            "purchase",
            day=day,
            item=item,
            units=units[item],
            promised=day + lead[item],
            arrives=day + lead[item] + delay,
            delay_told=day + told.astype(np.int64),
            imported=chain.items.imported[item],
            invoiced_after=self.rng.integers(3, 11, item.size),
        )
        state.on_order += units
        for arrival in np.unique(day + lead[item] + delay):
            chosen = day + lead[item] + delay == arrival
            load = state.purchases.setdefault(int(arrival), np.zeros_like(state.warehouse))
            load[item[chosen]] += units[item[chosen]]

    def _planned_sales(self, day: int, cover: Ints) -> Floats:
        """What the buyers expect to sell over the days to cover: the season and no surprises."""
        last = self.chain.size.day_count - 1
        middle = np.minimum(day + cover // 2, last)
        items = np.arange(self.chain.size.items)
        a_day = self.chain.item_day[middle, items] * (
            (self.chain.store_day[day] * (self.chain.stores.opened <= day))[:, None]
            * self.chain.taste
            * (self.chain.items.tier[None, :] <= self.chain.stores.range_width[:, None])
        ).sum(axis=0)
        still_sold = (self.chain.items.launched <= middle) & (middle <= self.chain.items.ended)
        return np.asarray(a_day * cover * still_sold)
