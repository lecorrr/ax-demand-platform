"""The invented electronics chain: its stores, items, prices, promotions and what customers want.

Nothing here comes from a real company. The shape is meant to be familiar: a few items sell every
day and most sell now and then, heaters go in winter, phones are replaced by newer ones.
"""

from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np
from numpy.typing import NDArray

from axdemand.errors import SimulationError
from axdemand.nights import is_week_start

Floats = NDArray[np.float64]
Ints = NDArray[np.int64]
Bools = NDArray[np.bool_]

DAYS_IN_YEAR = 365.25


@dataclass(frozen=True)
class Size:
    """How big the chain is and which days it lives through."""

    stores: int
    items: int
    opens: date  # the first business day
    go_live: date  # the first night the platform lands
    ends: date  # the night after the last business day that can be replayed

    def __post_init__(self) -> None:
        if not self.opens < self.go_live <= self.ends:
            raise SimulationError("a chain opens, then the platform goes live, then the days end")
        if not is_week_start(self.go_live):
            raise SimulationError("the platform goes live on a Monday, when forecasts are made")
        if self.stores < 3 or self.items < len(CATEGORIES):
            raise SimulationError(f"needs at least 3 stores and {len(CATEGORIES)} items")

    @property
    def day_count(self) -> int:
        return (self.ends - self.opens).days


@dataclass(frozen=True)
class Category:
    """A buyer group: how often its items sell in an average store, and when in the year."""

    code: str
    units_per_day: float
    price_uah: tuple[int, int]
    season_strength: float  # 0 is flat; 1 doubles at the peak and nearly stops half a year later
    season_peak: int  # day of the year
    gift: float  # how much December and Black Friday lift it
    life_months: int  # how long an item stays before a newer one replaces it; 0 is for good


CATEGORIES = (
    Category("PHONES", 0.42, (7_000, 48_000), 0.10, 350, 1.7, 22),
    Category("AUDIO", 0.55, (500, 9_000), 0.10, 350, 1.9, 0),
    Category("KITCHEN", 0.34, (900, 12_000), 0.15, 350, 1.6, 0),
    Category("LAPTOPS", 0.16, (16_000, 70_000), 0.15, 240, 1.3, 26),
    Category("TVS", 0.17, (9_000, 60_000), 0.20, 345, 1.4, 30),
    Category("LARGE", 0.14, (12_000, 40_000), 0.10, 180, 1.0, 0),
    Category("CLIMATE", 0.13, (11_000, 45_000), 0.95, 190, 0.3, 0),
    Category("HEATING", 0.20, (900, 7_000), 0.95, 5, 0.3, 0),
    Category("POWER", 0.18, (6_000, 60_000), 0.55, 5, 0.6, 0),
)


@dataclass(frozen=True)
class Stores:
    """The stores, one array entry per store."""

    codes: tuple[str, ...]  # of the warehouse that holds a store's stock
    numbers: tuple[str, ...]  # by which its tills call it
    size: Floats
    weekend: Floats  # how much busier Saturday and Sunday are
    opened: Ints  # index of the first business day; below zero is before the simulation starts
    range_width: Ints  # 0 carries the basics, 2 carries everything


@dataclass(frozen=True)
class Items:
    """The items, one array entry per item."""

    codes: tuple[str, ...]
    category: Ints
    units_per_day: Floats
    price_uah: Floats
    launched: Ints  # index of a business day
    ended: Ints
    tier: Ints  # the narrowest range that includes it
    imported: Bools


@dataclass(frozen=True)
class Promotions:
    """Planned price cuts: one entry per item and period, and the day each was entered in AX."""

    item: Ints
    first_day: Ints
    last_day: Ints
    percent: Ints
    entered: Ints


@dataclass(frozen=True)
class Chain:
    """Everything about the chain that does not depend on what customers do."""

    size: Size
    stores: Stores
    items: Items
    promotions: Promotions
    item_day: Floats  # days x items: expected units a day in an average store
    store_day: Floats  # days x stores: how busy the store is
    taste: Floats  # stores x items: what sells better here than elsewhere
    price_steps: Floats  # quarters x items: the list price in each quarter

    def day(self, index: int) -> date:
        return self.size.opens + timedelta(days=index)

    def listed(self, day: int) -> Bools:
        """Stores x items: what the assortment says each store carries that day."""
        in_range = self.items.tier[None, :] <= self.stores.range_width[:, None]
        on_sale = (self.items.launched <= day) & (day <= self.items.ended)
        is_open = self.stores.opened <= day
        return np.asarray(in_range & on_sale[None, :] & is_open[:, None])

    def expected(self, day: int) -> Floats:
        """Stores x items: units customers want that day, on average."""
        rates = self.store_day[day][:, None] * self.item_day[day][None, :] * self.taste
        return np.asarray(rates * self.listed(day))


def _build_stores(size: Size, rng: np.random.Generator) -> Stores:
    scale = np.clip(rng.lognormal(0.0, 0.45, size.stores), 0.45, 2.4)
    opened = np.full(size.stores, -1)
    # Two of the newer stores open while the platform's history runs.
    opened[-2:] = np.array([0.35, 0.68]) * size.day_count
    return Stores(
        codes=tuple(f"S{number:03d}" for number in range(1, size.stores + 1)),
        numbers=tuple(f"UA-{100 + number}" for number in range(1, size.stores + 1)),
        size=scale,
        weekend=rng.uniform(1.1, 1.7, size.stores),
        opened=opened.astype(np.int64),
        range_width=np.digitize(scale, [0.7, 1.15]).astype(np.int64),
    )


def _build_items(size: Size, rng: np.random.Generator) -> Items:
    category = np.arange(size.items) % len(CATEGORIES)
    kinds = [CATEGORIES[index] for index in category]
    launched = np.where(
        rng.random(size.items) < 0.6,
        -rng.integers(30, 500, size.items),
        rng.integers(0, int(size.day_count * 0.85), size.items),
    )
    life = np.array([kind.life_months * 30 or 10 * size.day_count for kind in kinds])
    popularity = rng.lognormal(-0.35, 0.8, size.items)
    low, high = np.array([kind.price_uah for kind in kinds]).T
    return Items(
        codes=tuple(f"{kind.code[:3]}-{number:05d}" for number, kind in enumerate(kinds, 1)),
        category=category.astype(np.int64),
        units_per_day=np.array([kind.units_per_day for kind in kinds]) * popularity,
        price_uah=np.asarray(
            np.round(np.exp(rng.uniform(np.log(low), np.log(high))), -1) - 1, dtype=np.float64
        ),
        launched=launched.astype(np.int64),
        ended=(launched + life * rng.uniform(0.8, 1.3, size.items)).astype(np.int64),
        tier=rng.choice(3, size.items, p=[0.55, 0.25, 0.2]).astype(np.int64),
        imported=rng.random(size.items) < 0.6,
    )


def _build_promotions(size: Size, items: Items, rng: np.random.Generator) -> Promotions:
    per_item = rng.poisson(4.0 * size.day_count / DAYS_IN_YEAR, size.items)
    item = np.repeat(np.arange(size.items), per_item)
    first = rng.integers(0, size.day_count, item.size)
    # Most are planned weeks ahead; one in six is decided a few days before.
    notice = np.where(
        rng.random(item.size) < 1 / 6,
        rng.integers(1, 5, item.size),
        rng.integers(14, 46, item.size),
    )
    order = np.lexsort((first, item))
    item, first, notice = item[order], first[order], notice[order]
    last = first + rng.integers(6, 14, item.size)
    # Two promotions of one item never overlap: the later one is dropped.
    keep = np.ones(item.size, dtype=bool)
    end_of_kept: dict[int, int] = {}
    for index in range(item.size):
        if first[index] <= end_of_kept.get(item[index], -1):
            keep[index] = False
        else:
            end_of_kept[item[index]] = last[index]
    percent = rng.choice([10, 15, 20, 25, 30], item.size)
    return Promotions(
        *(values[keep].astype(np.int64) for values in (item, first, last, percent, first - notice))
    )


def _seasons(size: Size, dates: list[date]) -> Floats:
    """Days x categories: the time of the year, and the weeks everybody shops."""
    day_of_year = np.array([day.timetuple().tm_yday for day in dates])
    factors = np.ones((len(dates), len(CATEGORIES)))
    for index, kind in enumerate(CATEGORIES):
        angle = 2 * np.pi * (day_of_year - kind.season_peak) / DAYS_IN_YEAR
        factors[:, index] = np.maximum(0.05, 1 + kind.season_strength * np.cos(angle))
        december = np.array([day.month == 12 and day.day >= 5 for day in dates])
        factors[december, index] *= 1 + 0.45 * kind.gift
        friday = np.array([_is_black_friday_weekend(day) for day in dates])
        factors[friday, index] *= 1 + 0.9 * kind.gift
    return factors


def _is_black_friday_weekend(day: date) -> bool:
    """From Thursday to Sunday around the last Friday of November."""
    last_friday = max(
        date(day.year, 11, number)
        for number in range(24, 31)
        if date(day.year, 11, number).weekday() == 4
    )
    return -1 <= (day - last_friday).days <= 2


def _item_demand(
    size: Size, items: Items, promotions: Promotions, seasons: Floats, rng: np.random.Generator
) -> tuple[Floats, Floats]:
    """Days x items: expected units a day in an average store; and the list price by quarter."""
    days = np.arange(size.day_count)[:, None]
    age = days - items.launched[None, :]
    ramp = np.clip((age + 7) / 35, 0.2, 1.0)
    life = np.maximum(items.ended - items.launched, 1)[None, :]
    fading = np.clip(1.25 - 0.9 * np.clip(age / life - 0.35, 0, 1), 0.3, 1.0)
    # What nobody can know in advance: every item has better and worse weeks of its own.
    weeks = size.day_count // 7 + 1
    mood = np.zeros((weeks, size.items))
    for week in range(1, weeks):
        mood[week] = 0.8 * mood[week - 1] + rng.normal(0, 0.13, size.items)
    growth = np.exp(0.04 * days / DAYS_IN_YEAR)

    quarters = size.day_count // 91 + 1
    steps = np.exp(np.cumsum(rng.normal(0.008, 0.035, (quarters, size.items)), axis=0))
    prices = np.maximum(np.round(items.price_uah[None, :] * steps, -1) - 1, 9)
    dearer = (prices / prices[0])[np.arange(size.day_count) // 91]

    demand = items.units_per_day * seasons[:, items.category] * ramp * fading * growth
    demand = demand * np.exp(mood[np.arange(size.day_count) // 7]) * dearer**-1.2
    for item, first, last, percent in zip(
        promotions.item, promotions.first_day, promotions.last_day, promotions.percent, strict=True
    ):
        demand[first : last + 1, item] *= 1 + 3.2 * percent / 100
    return demand, prices


def build_chain(size: Size, seed: int) -> Chain:
    """Invent a chain. The same size and seed always give the same one."""
    rng = np.random.default_rng([seed, 1])
    stores, items = _build_stores(size, rng), _build_items(size, rng)
    promotions = _build_promotions(size, items, rng)
    dates = [size.opens + timedelta(days=index) for index in range(size.day_count)]
    item_day, prices = _item_demand(size, items, promotions, _seasons(size, dates), rng)
    is_weekend = np.array([day.weekday() >= 5 for day in dates])
    busy = np.where(is_weekend[:, None], stores.weekend[None, :], 1.0)
    return Chain(
        size=size,
        stores=stores,
        items=items,
        promotions=promotions,
        item_day=item_day,
        store_day=busy / busy.mean(axis=0) * stores.size,
        taste=rng.lognormal(-0.06, 0.35, (size.stores, size.items)),
        price_steps=prices,
    )
