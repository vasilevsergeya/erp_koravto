from __future__ import annotations

import asyncio
import logging
import re
from urllib.parse import urlsplit
import time
from dataclasses import dataclass, field
from contextvars import ContextVar
from contextlib import asynccontextmanager
from typing import Awaitable, Callable, TypeVar

import httpx

from . import events
from .cache import LookupCache
from .config import Settings
from .dispatcher import Dispatcher, Paused, retry_seconds
from .parser import (
    MobisBlockedError, MobisMaintenanceError, MobisRateLimitedError,
    MobisSessionExpiredError, MobisSourceError, ParsedPrice, ParsedStore,
    parse_max_page, parse_price, parse_stores, validate_source_status,
)

BRANDS = {"HYUNDAI": "H", "KIA": "K"}
logger = logging.getLogger(__name__)
T = TypeVar("T")


class MobisClientError(RuntimeError):
    pass


class MobisUnavailableError(MobisClientError):
    """All bounded attempts failed; the result is unknown, never absent."""

    def __init__(self, message, *, retryable=True):
        super().__init__(message)
        self.retryable = retryable


class FailureBudget:
    """Reserve outstanding attempts so the two brands cannot overshoot."""
    def __init__(self):
        self.remaining = 5
        self.pending = 0
        self.changed = asyncio.Event()

    async def reserve(self):
        while self.pending >= self.remaining:
            if not self.remaining:
                raise MobisUnavailableError("Five failed attempts for this lookup")
            self.changed.clear()
            await self.changed.wait()
        self.pending += 1

    def finish(self, failed):
        self.pending -= 1
        self.remaining -= int(failed)
        self.changed.set()


_budget: ContextVar[FailureBudget | None] = ContextVar("lookup_budget", default=None)


@asynccontextmanager
async def lookup_budget():
    token = _budget.set(FailureBudget())
    try:
        yield
    finally:
        _budget.reset(token)


@dataclass
class ProxyState:
    index: int
    proxy: str | None = field(repr=False)
    client: httpx.AsyncClient | None = field(default=None, repr=False)
    warmed: dict[str, float] = field(default_factory=dict)
    busy: bool = False
    available_at: float = 0.0
    failures: int = 0
    completed: int = 0
    warming: bool = False
    last_http: float = -float("inf")
    prior_page: float = -float("inf")
    waiting_for_http: bool = False
    queue_seconds: float = 0.0
    disabled: str = ""
    denied_until: float = 0.0
    generation: int = 0
    queue: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    latency_seconds: float | None = None


@dataclass
class PartRoute:
    state: ProxyState
    generation: int
    expires_at: float
    users: int = 0
    gate: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    finished_at: float = -float("inf")
    last_index: int | None = None
    denied: bool = False

    def check(self, now: float) -> None:
        state = self.state
        if self.denied or state.disabled == "blocked":
            raise MobisUnavailableError("Mobis request denied", retryable=False)
        if state.disabled or state.generation != self.generation:
            raise MobisUnavailableError("Assigned proxy unavailable")
        if state.denied_until > now:
            raise MobisUnavailableError("Mobis access restricted")


class ProxyPool:
    """Round-robin by part. Only one operation may use a proxy at a time."""

    def __init__(self, settings: Settings, dispatcher: Dispatcher | None = None) -> None:
        self.settings = settings
        self.dispatcher = dispatcher or Dispatcher(
            settings.global_interval_seconds, settings.proxy_min_interval_seconds,
        )
        proxies = tuple(dict.fromkeys(settings.proxies)) or (None,)
        self.states = [ProxyState(i, proxy) for i, proxy in enumerate(proxies)]
        self.cursor = 0
        self.condition = asyncio.Condition()
        self._routes: dict[str, PartRoute] = {}
        self._next_sweep = 0.0

    def _next_proxy(self, now: float) -> ProxyState:
        active = [s for s in self.states if not s.disabled and s.denied_until <= now]
        if not active:
            raise MobisUnavailableError("No available proxies")
        # A busy slot keeps its place in rotation. Its work is queued in acquire.
        state = min(active, key=lambda s: (s.index - self.cursor) % len(self.states))
        self.cursor = (state.index + 1) % len(self.states)
        return state

    @asynccontextmanager
    async def bind(self, number: str):
        # /price, /stores and private stock requests have separate asyncio tasks.
        # Look up and reserve the route without yielding to another task.
        key = re.sub(r"[\s\-‐‑‒–—−]+", "", number).upper()
        now = time.monotonic()
        if now >= self._next_sweep:
            self._routes = {k: v for k, v in self._routes.items() if v.users or v.expires_at > now}
            self._next_sweep = now + 60
        route = self._routes.get(key)
        if route is None or (not route.users and route.expires_at <= now):
            state = self._next_proxy(now)
            route = self._routes[key] = PartRoute(state, state.generation, now + self.settings.session_ttl_seconds)
        route.users += 1
        try:
            yield route
        finally:
            route.users -= 1
            if not route.denied and not route.state.disabled and route.generation == route.state.generation:
                route.expires_at = time.monotonic() + self.settings.session_ttl_seconds

    def _ready_at(self, state: ProxyState) -> float:
        # Keep server/cooldown deadlines separate from the adjustable delay.
        return max(state.available_at, state.denied_until,
                   state.last_http + self.dispatcher.limits.proxy_interval_seconds)

    async def wait_for_page(self, route: PartRoute):
        async with self.condition:
            while True:
                now = time.monotonic()
                route.check(now)
                delay = route.finished_at + self.dispatcher.limits.proxy_interval_seconds - now
                if delay <= 0:
                    return
                try:
                    async with asyncio.timeout(delay):
                        await self.condition.wait()
                except TimeoutError:
                    pass

    async def page_target(self, route: PartRoute) -> PartRoute:
        """Pick once per continuation, leaving the part's primary binding intact."""
        last = route.last_index if route.last_index is not None else route.state.index
        async with self.condition:
            while True:
                now = time.monotonic()
                route.check(now)
                wake_at = None
                for offset in range(1, len(self.states) + 1):
                    state = self.states[(last + offset) % len(self.states)]
                    if state.disabled or state.busy or state.queue.locked():
                        continue
                    ready = self._ready_at(state)
                    if ready <= now:
                        return PartRoute(state, state.generation, route.expires_at)
                    wake_at = min(wake_at, ready) if wake_at is not None else ready
                try:
                    async with asyncio.timeout(None if wake_at is None else wake_at - now):
                        await self.condition.wait()
                except TimeoutError:
                    pass

    async def acquire(self, route: PartRoute) -> ProxyState:
        state = route.state
        async with state.queue, self.condition:
            while True:
                now = time.monotonic()
                route.check(now)
                ready = self._ready_at(state)
                if not state.busy and ready <= now:
                    state.busy = True
                    return state
                delay = None if state.busy else ready - now
                try:
                    async with asyncio.timeout(delay):
                        await self.condition.wait()
                except TimeoutError:
                    pass
                except asyncio.CancelledError:
                    # A queued primary can be the only thing holding up a page.
                    self.condition.notify_all()
                    raise

    def _finish(self, state: ProxyState, error: BaseException | None) -> None:
        now = time.monotonic()
        if isinstance(error, (MobisBlockedError, MobisRateLimitedError)):
            state.denied_until = now + 30
        state.busy = False
        state.waiting_for_http = False
        state.last_http = now
        state.prior_page = -float("inf")
        self.condition.notify_all()

    async def release(self, state: ProxyState, elapsed: float, error: Exception | None) -> None:
        async with self.condition:
            state.completed += 1
            state.latency_seconds = elapsed if state.latency_seconds is None else (
                0.8 * state.latency_seconds + 0.2 * elapsed
            )
            cooldown = 0.0
            if error is not None:
                state.failures += 1
                cooldown = min(30.0, self.settings.proxy_cooldown_seconds * 2 ** min(state.failures - 1, 4))
                if isinstance(error, (MobisBlockedError, MobisRateLimitedError)):
                    cooldown = max(cooldown, 30.0)
                elif isinstance(error, MobisSessionExpiredError):
                    cooldown = self.settings.proxy_cooldown_seconds
            else:
                state.failures = 0
                if self.settings.proxy_slow_seconds and state.latency_seconds > self.settings.proxy_slow_seconds:
                    cooldown = self.settings.proxy_cooldown_seconds
            state.available_at = max(state.available_at, time.monotonic() + cooldown)
            self._finish(state, error)


class MobisClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.pool = ProxyPool(settings)
        self.history = None
        self.cache = LookupCache()
        self.dispatcher = self.pool.dispatcher
        self._states_by_proxy = {s.proxy: s for s in self.pool.states}

    def _attempt_count(self) -> int:
        return min(5, max(1, self.settings.request_attempts))

    def _make_http_client(self, proxy: str | None) -> httpx.AsyncClient:
        # HTTPX runs these hooks on warmup, the actual request and redirects.
        async def pace(request):
            state = self._states_by_proxy[proxy]
            queued = time.monotonic()
            state.waiting_for_http = True
            try:
                await self.dispatcher.enter(
                    state.index, previous=max(state.last_http, state.prior_page)
                )
            finally:
                # Deliberate pacing, including warm-ups, is not slow upstream I/O.
                state.queue_seconds += time.monotonic() - queued
            state.waiting_for_http = False
            state.last_http = time.monotonic()
            events.begin_http(state.index, state.warming)

        async def after_response(response):
            # Include response time even for redirects and the warmup page.
            state = self._states_by_proxy[proxy]
            try:
                await response.aread()
                events.received(response)
            finally:
                state.last_http = time.monotonic()
                self.dispatcher.leave(state.index)

        return httpx.AsyncClient(
            event_hooks={"request": [pace], "response": [after_response]}, trust_env=False,
            base_url=self.settings.mobis_base_url,
            headers={
                "Accept": "text/html, */*; q=0.01",
                "Accept-Language": "en-US,en;q=0.9",
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/125.0.0.0 Safari/537.36"
                ),
                "X-Requested-With": "XMLHttpRequest",
            },
            proxy=proxy,
            timeout=httpx.Timeout(self.settings.timeout_seconds, connect=min(5.0, self.settings.timeout_seconds)),
            limits=httpx.Limits(max_connections=1, max_keepalive_connections=1, keepalive_expiry=60.0),
            follow_redirects=True,
        )

    async def _discard_client(self, state: ProxyState) -> None:
        client, state.client = state.client, None
        state.warmed.clear()
        if client is not None:
            await client.aclose()

    async def aclose(self) -> None:
        await asyncio.gather(*(self._discard_client(state) for state in self.pool.states))

    async def _get_once(
        self, path: str, params: dict[str, str | int], referer_path: str, proxy: str | None,
    ) -> str:
        state = self._states_by_proxy[proxy]
        if not self.dispatcher.permits(state.index):
            raise Paused()
        if state.client is None:
            state.client = self._make_http_client(proxy)
        client = state.client
        headers = {"Referer": f"{self.settings.mobis_base_url}{referer_path}"}
        try:
            warmed_at = state.warmed.get(referer_path)
            if warmed_at is None or time.monotonic() - warmed_at >= self.settings.session_ttl_seconds:
                state.warming = True
                try:
                    warmup = await client.get(referer_path, headers=headers)
                finally:
                    state.warming = False
                warmup.raise_for_status()
                self._respect_deadline(warmup)
                validate_source_status(warmup.text)
                events.warmup_complete()
                state.warmed[referer_path] = time.monotonic()
            response = await client.get(path, params=params, headers=headers)
            response.raise_for_status()
            self._respect_deadline(response)
            return response.text
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (401, 403):
                error = MobisBlockedError("Mobis denied access")
                error.authentication_required = exc.response.status_code == 401
                error.retry_after = retry_seconds(exc.response.headers.get("Retry-After"))
                raise error from None
            if exc.response.status_code == 429:
                error = MobisRateLimitedError("Mobis returned HTTP 429")
                error.retry_after = retry_seconds(exc.response.headers.get("Retry-After"))
                raise error from None
            if exc.response.status_code == 503 and "Retry-After" in exc.response.headers:
                error = MobisMaintenanceError("Mobis temporarily unavailable")
                error.retry_after = retry_seconds(exc.response.headers["Retry-After"])
                raise error from None
            raise MobisClientError(f"Mobis returned HTTP {exc.response.status_code}") from None
        except httpx.HTTPError as exc:
            # Never put proxy URLs/passwords or raw transport exceptions in API errors/logs.
            raise MobisClientError(f"Mobis transport error ({type(exc).__name__})") from None
        except MobisSourceError:
            raise
        except Exception as exc:
            raise MobisClientError(f"Mobis client error ({type(exc).__name__})") from None
        finally:
            # Failed connections/cancellations can skip the response hook.
            self.dispatcher.leave(state.index)

    @staticmethod
    def _respect_deadline(response):
        # Some catalogue refusals are flags inside an HTTP 200 page.
        wait = retry_seconds(response.headers.get("Retry-After"))
        if wait:
            try:
                validate_source_status(response.text)
            except MobisSourceError as exc:
                exc.retry_after = wait
                raise
            error = MobisRateLimitedError("Mobis requested a delay")
            error.retry_after = wait
            raise error

    async def _collect_with_retry(
        self, path: str, params: dict[str, str | int], referer_path: str, parser: Callable[[str], T], tried=None,
    ) -> T:
        with events.page(self.history, params) as event:
            return await self._collect_page(path, params, referer_path, parser, tried, event)

    async def _collect_page(self, path, params, referer_path, parser, tried, event):
        budget = _budget.get() or FailureBudget()
        last_error: Exception | None = None
        if self.dispatcher.paused:
            raise MobisUnavailableError("Mobis access restricted")
        number = params["inText"] if "inText" in params else params["ptno"]
        try:
            async with (
                asyncio.timeout(self.settings.request_deadline_seconds),
                self.pool.bind(str(number)) as route,
                route.gate,
            ):
                # Both brands, price and stock share this gate. Keep the pause
                # after a response even if the next page uses a different slot.
                await self.pool.wait_for_page(route)
                continuation = "ptno" in params and int(params["pageIndex"]) > 1
                target = route
                for attempt in range(1, self._attempt_count() + 1):
                    event.attempt, event.waiting = attempt, True
                    if self.dispatcher.paused:
                        raise MobisUnavailableError("Mobis access restricted")
                    route.check(time.monotonic())
                    await budget.reserve()
                    try:
                        if continuation and attempt == 1:
                            target = await self.pool.page_target(route)
                        state = await self.pool.acquire(target)
                    except BaseException:
                        budget.finish(False)
                        raise
                    state.prior_page = route.finished_at
                    state.queue_seconds = 0.0
                    started = time.monotonic()
                    error: Exception | None = None
                    try:
                        if self.dispatcher.paused:
                            raise Paused()
                        if tried is not None:
                            tried.append(("proxy_"+str(state.index+1), urlsplit(state.proxy).netloc.rsplit("@",1)[-1]))
                        html = await self._get_once(path, params, referer_path, state.proxy)
                        # Parsers only return empty for a validated no-data response.
                        # Maintenance, expired sessions, rate limits and malformed HTML raise.
                        return event.done(parser(html))
                    except asyncio.CancelledError as exc:
                        error = exc
                        raise
                    except (MobisSourceError, MobisClientError) as exc:
                        error = last_error = exc
                        event.flush(exc)
                        if self.dispatcher.individual_denial(exc):
                            # Do not let a queued brand, price or later page
                            # replay a refused lookup on the primary proxy.
                            route.denied = True
                            route.expires_at = time.monotonic() + self.settings.session_ttl_seconds
                        self.dispatcher.observe(state.index, exc)
                        if isinstance(exc, Paused):
                            raise MobisUnavailableError("Mobis access restricted") from None
                        await self._discard_client(state)
                        logger.warning(
                            "Mobis attempt %s/%s failed on proxy #%s (%s)",
                            attempt, self._attempt_count(), state.index + 1, type(exc).__name__,
                        )
                        # A concurrent admin resume during aclose must not replay
                        # the denied request, even if the global pause has ended.
                        if self.dispatcher.individual_denial(exc):
                            raise MobisUnavailableError("Mobis request denied", retryable=False) from exc
                        if isinstance(exc, MobisBlockedError) or self.dispatcher.paused:
                            raise MobisUnavailableError("Mobis access restricted") from None
                    finally:
                        route.last_index = state.index
                        route.finished_at = time.monotonic()
                        budget.finish(error is not None and not isinstance(error, asyncio.CancelledError))
                        if error is None:
                            self.dispatcher.observe(state.index, None)
                        elapsed = max(0, time.monotonic() - started - state.queue_seconds)
                        await self.pool.release(state, elapsed, error)
        except TimeoutError:
            raise MobisUnavailableError("Mobis request deadline exceeded; availability is unknown") from None
        error_type = type(last_error).__name__ if last_error else "unknown"
        raise MobisUnavailableError(
            f"Mobis collection failed after {self._attempt_count()} attempt(s) ({error_type}); availability is unknown"
        ) from None

    async def _brands(self, operation: Callable[[str], Awaitable[T]], brand: str | None) -> dict[str, T]:
        names = (brand,) if brand is not None else tuple(BRANDS)
        if any(name not in BRANDS for name in names):
            raise ValueError("brand must be HYUNDAI or KIA")
        async with lookup_budget():
            tasks = [asyncio.create_task(operation(name)) for name in names]
        try:
            values = await asyncio.gather(*tasks)
        except BaseException:
            # A failed brand must not leave its sibling issuing requests in the background.
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        return dict(zip(names, values))

    async def get_brand_price(self, part_number: str, brand: str) -> ParsedPrice | None:
        number = re.sub(r"[\s\-‐‑‒–—−]+", "", part_number).upper()

        async def fetch() -> ParsedPrice | None:
            return await self._collect_with_retry(
                "/simple_search_partLoad_v2.do",
                {"pageIndex": 1, "hkgb": BRANDS[brand], "vtyp": "", "catSeq": "", "srchType": "ptno", "inText": number},
                "/simple_search_part.do", lambda html: parse_price(html, number),
            )

        return await self.cache.price(number, brand, fetch)

    async def get_prices(self, part_number: str, brand: str | None = None) -> dict[str, ParsedPrice | None]:
        return await self._brands(lambda name: self.get_brand_price(part_number, name), brand)

    async def get_brand_stores(
        self, part_number: str, brand: str, *, first_page_only: bool = False,
    ) -> list[ParsedStore]:
        number = re.sub(r"[\s\-‐‑‒–—−]+", "", part_number).upper()

        async def fetch(page: int) -> tuple[list[ParsedStore], int]:
            params = {"pageIndex": page, "hkgb": BRANDS[brand], "stype": "", "sido": "", "sigungu": "", "ptno": number}
            return await self._collect_with_retry(
                "/simple_search_inventoryLoad_v2.do", params, "/simple_search_inventory.do",
                lambda html: (parse_stores(html), parse_max_page(html) if page == 1 else 1),
            )

        return await self.cache.stores(number, brand, first_page_only, self.settings.max_store_pages, fetch)

    async def get_stores(self, part_number: str, brand: str | None = None) -> dict[str, list[ParsedStore]]:
        return await self._brands(lambda name: self.get_brand_stores(part_number, name), brand)

    async def has_stock(self, part_number: str) -> bool:
        """Only two confirmed empty pages establish absence. A refusal stops the lookup."""
        try:
            async with asyncio.timeout(self.settings.request_deadline_seconds), lookup_budget():
                for brand in BRANDS:
                    if await self.get_brand_stores(part_number, brand, first_page_only=True):
                        return True
                return False
        except TimeoutError:
            raise MobisUnavailableError("Mobis request deadline exceeded; availability is unknown") from None


def is_source_blocked(exc: Exception) -> bool:
    return isinstance(exc, MobisBlockedError)
