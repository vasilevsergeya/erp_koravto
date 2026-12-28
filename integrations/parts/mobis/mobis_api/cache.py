"""One event loop, one shared cache of validated MOBIS data, never sale quotes."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, replace
from time import monotonic, time

from . import events

from .parser import ParsedPrice, ParsedStore

# The HTTP handler owns the list. Record observations in the caller's context,
# including followers of a task started by a different request.
evidence_age: ContextVar[list[float] | None] = ContextVar("evidence_age", default=None)
PRICE_TTL = 6 * 3600
NO_PRICE_TTL = 3 * 3600
STOCK_TTL = 30 * 60
Key = tuple[str, str, str]


@dataclass(frozen=True, slots=True)
class _Result:
    observed: float
    ttl: int
    price: ParsedPrice | None = None
    stores: tuple[ParsedStore, ...] = ()
    first_count: int = 0
    last_page: int = 1
    pages_read: int = 1

    @property
    def units(self) -> int:
        # Charge for every row, including long labels, not just for each SKU.
        rows = (self.price,) if self.price else self.stores
        return 1 + sum(1 + sum(len(v or "") for v in vars(row).values()) // 128 for row in rows)


@dataclass(slots=True)
class _Flight:
    task: asyncio.Task[_Result]
    users: int = 0


class LookupCache:
    def __init__(self, capacity: int = 16384) -> None:
        self.history = None
        self.capacity = capacity
        self._size = 0
        self._entries: OrderedDict[Key, _Result] = OrderedDict()
        self._flights: dict[Key, _Flight] = {}
        self._collecting: dict[Key, _Result] = {}
        self.hits = self.joined = 0

    def _read(self, key: Key) -> _Result | None:
        entry = self._entries.get(key)
        if entry is not None:
            if monotonic() - entry.observed < entry.ttl:
                self._entries.move_to_end(key)
                return entry
            self._size -= self._entries.pop(key).units
        return None

    def _save(self, key: Key, entry: _Result) -> None:
        # A late first-page waiter must never overwrite a complete snapshot.
        old = self._entries.get(key)
        if old is not None and (old.observed, old.pages_read) >= (entry.observed, entry.pages_read):
            return
        units = entry.units
        if units > self.capacity or len(key[1]) > 64 or monotonic() - entry.observed >= entry.ttl:
            return
        if old is not None:
            self._size -= self._entries.pop(key).units
        while self._entries and self._size + units > self.capacity:
            self._size -= self._entries.popitem(last=False)[1].units
        self._entries[key] = entry
        self._size += units

    async def _share(self, key: Key, load: Callable[[], Awaitable[_Result]]) -> _Result:
        flight = self._flights.get(key)
        follower = flight is not None
        started = (time(), monotonic()) if follower else None
        if flight is None:
            # No await between testing and reserving. The task inherits the
            # initiating request's source and per-lookup failure budget.
            flight = self._flights[key] = _Flight(asyncio.create_task(load()))
        flight.users += 1
        try:
            result = await asyncio.shield(flight.task)
            if follower:
                self.joined += result.pages_read
                events.reuse(self.history, key, "joined", result, started=started)
            return result
        except BaseException as exc:
            if follower:
                events.reuse(self.history, key, "joined", error=exc, started=started)
            raise
        finally:
            flight.users -= 1
            if not flight.users:
                del self._flights[key]
                if not flight.task.done():
                    flight.task.cancel()
                    await asyncio.gather(flight.task, return_exceptions=True)
                elif not flight.task.cancelled():
                    # The last waiter can be cancelled in the same event-loop
                    # turn as a failing producer, before shield receives it.
                    flight.task.exception()

    @staticmethod
    def _record(result: _Result) -> None:
        observations = evidence_age.get()
        if observations is not None:
            observations.append(result.observed)

    async def price(
        self, number: str, brand: str, fetch: Callable[[], Awaitable[ParsedPrice | None]],
    ) -> ParsedPrice | None:
        key = ("price", number, brand)

        async def load() -> _Result:
            price = await fetch()
            return _Result(monotonic(), NO_PRICE_TTL if price is None else PRICE_TTL, price)

        result = self._read(key)
        if result is None:
            result = await self._share(key, load)
            # None means a validated miss. A row without a usable price is
            # incomplete, and is neither a price nor proof of absence.
            if result.price is None or result.price.price:
                self._save(key, result)
        else:
            self.hits += 1
            events.reuse(self.history, key, "cache", result)
        self._record(result)
        return result.price

    async def stores(
        self, number: str, brand: str, first_only: bool, max_pages: int,
        fetch: Callable[[int], Awaitable[tuple[list[ParsedStore], int]]],
    ) -> list[ParsedStore]:
        key = ("stores", number, brand)
        page_key = ("first", number, brand)

        async def first_page() -> _Result:
            rows, last = await fetch(1)
            return _Result(monotonic(), STOCK_TTL, stores=tuple(rows), first_count=len(rows), last_page=last)

        async def collect() -> _Result:
            # Join a live first page, but never append new pages to an
            # earlier multi-page snapshot. A single-page result is complete.
            first = await self._share(page_key, first_page)
            if not first.stores or first.last_page == 1:
                return first
            self._collecting[key] = first
            try:
                stores = list(first.stores)
                pages = 1
                for page in range(2, min(first.last_page, max_pages) + 1):
                    rows, _ = await fetch(page)
                    pages += 1
                    if not rows:
                        # Keep the existing API boundary; don't cache a list
                        # that ended before the advertised final page.
                        return replace(first, stores=tuple(stores), pages_read=pages, ttl=0)
                    stores.extend(rows)
                return replace(first, stores=tuple(stores), pages_read=pages)
            finally:
                if self._collecting.get(key) is first:
                    del self._collecting[key]

        result = self._read(key)
        live = self._collecting.get(key)
        if first_only and live and monotonic() - live.observed < STOCK_TTL:
            result = live
            self.joined += 1
            events.reuse(self.history, key, "joined", result)
        elif result and (first_only or result.pages_read == result.last_page):
            self.hits += 1 if first_only else result.pages_read
            events.reuse(self.history, key, "cache", result)
        elif first_only:
            result = await self._share(page_key, first_page)
            self._save(key, result)
        else:
            result = await self._share(key, collect)
            if result.pages_read == result.last_page:
                self._save(key, result)
        self._record(result)
        return list(result.stores[:result.first_count] if first_only else result.stores)
