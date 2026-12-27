import asyncio
import time
from collections import defaultdict
from dataclasses import replace
from unittest.mock import AsyncMock

import httpx
import pytest

from mobis_api.client import MobisClient, MobisUnavailableError
from mobis_api.config import load_settings
from mobis_api.control import stock
from mobis_api.parser import MobisBlockedError, MobisRateLimitedError
from mobis_api.registry import Registry

EMPTY = '<div class="nodata">검색된 보유점이 없습니다</div>'
A, B = "877112K000", "877112K001"


def managed(tmp_path, interval=0):
    config = replace(
        load_settings(tmp_path / "test.ini"),
        proxies=tuple(f"http://proxy.example:{8001+i}" for i in range(20)),
        proxy_min_interval_seconds=interval,
    )
    client = MobisClient(config)
    client.pool = Registry(client, tmp_path / "registry.sqlite3")
    return client


def test_separate_price_stores_and_stock_calls_share_routes_and_wrap(tmp_path):
    async def run():
        client = managed(tmp_path)
        seen = defaultdict(list)

        async def record(path, params, referer_path, proxy):
            number = params.get("inText") or params["ptno"]
            seen[number].append(proxy)
            await asyncio.sleep(0)
            return EMPTY

        client._get_once = record
        try:
            for i in range(22):
                number = f"877112K{i:03}"
                await asyncio.gather(client.get_prices(number), client.get_stores(number))
                answer = await stock(client, f"87711-2k{i:03}")
                assert answer["status"] == "ok"
                assert seen[number] == [client.settings.proxies[i % 20]] * 6
            await client.get_prices("87711 2k000", "KIA")
            assert client.cache.hits == 1 and len(seen[A]) == 6
            async with client.pool.bind("87711 2k000") as route:
                assert route.state.proxy == client.settings.proxies[0]
            assert not any(state.busy for state in client.pool.states)
        finally:
            client.pool.shutdown()

    asyncio.run(run())


def test_two_seconds_after_response_including_redirect_and_warmup(tmp_path):
    async def run():
        client = managed(tmp_path, interval=2)
        events = defaultdict(list)

        def transport_for(proxy):
            async def handle(request):
                calls = events[proxy]
                started = time.monotonic()
                await asyncio.sleep(0.045)
                calls.append((started, time.monotonic(), request.url.params.get("inText")
                              or request.url.params.get("ptno")))
                if len(calls) == 1:
                    return httpx.Response(302, headers={"location": "/landing"})
                return httpx.Response(200, text=EMPTY)
            return httpx.MockTransport(handle)

        try:
            for state in client.pool.states[:2]:
                original = client._make_http_client(state.proxy)
                await original.aclose()
                state.client = httpx.AsyncClient(
                    base_url="https://catalog.example", follow_redirects=True,
                    event_hooks=original.event_hooks, transport=transport_for(state.proxy),
                )
            await asyncio.gather(client.get_prices(A), client.get_stores(A),
                                 client.get_prices(B), client.get_stores(B))
            assert len(events) == 2
            for number, proxy in zip((A, B), client.settings.proxies):
                calls = events[proxy]
                assert len(calls) == 7
                assert [n for _, _, n in calls if n] == [number] * 4
                assert all(nxt[0] - prev[1] >= 1.99 for prev, nxt in zip(calls, calls[1:]))
        finally:
            await client.aclose()
            client.pool.shutdown()

    asyncio.run(run())


@pytest.mark.parametrize("error", [MobisBlockedError, MobisRateLimitedError])
def test_denial_stops_queued_calls_without_switching_proxy(tmp_path, error):
    async def run():
        client = managed(tmp_path)
        async def reject(*args):
            await asyncio.sleep(0.01)
            raise error("restricted")
        client._get_once = AsyncMock(side_effect=reject)
        try:
            results = await asyncio.gather(client.get_prices(A), client.get_stores(A),
                                           return_exceptions=True)
            assert all(isinstance(r, MobisUnavailableError) for r in results)
            assert client._get_once.await_count == 1
            assert client.pool.rows[0]["failed"] == 1
            assert not any(state.busy for state in client.pool.states)
        finally:
            client.pool.shutdown()

    asyncio.run(run())


def test_disabled_and_replaced_proxy_cannot_move_an_active_lookup(tmp_path):
    async def run():
        client = managed(tmp_path)
        pool = client.pool
        client._get_once = AsyncMock(return_value=EMPTY)
        try:
            await client.get_prices(A, "KIA")
            await pool.change("disable", 1, {"revision": 1})
            with pytest.raises(MobisUnavailableError):
                await client.get_stores(A)
            await pool.change("edit", 1, dict(revision=2, endpoint="http://proxy.example:9200",
                                              name="changed", username=""))
            await pool.change("enable", 1, {"revision": 3})
            with pytest.raises(MobisUnavailableError):
                await client.get_prices(A)
            await client.get_prices(B, "KIA")
            assert [call.args[-1] for call in client._get_once.await_args_list] == list(client.settings.proxies[:2])
        finally:
            pool.shutdown()

    asyncio.run(run())


def test_expiry_never_evicts_busy_route_and_cancelled_waiter_releases_it(tmp_path):
    async def run():
        client = managed(tmp_path)
        pool = client.pool
        try:
            async with pool.bind(A) as first:
                state = await pool.acquire(first)
                first.expires_at = pool._next_sweep = 0
                waiter = asyncio.create_task(client.get_prices(A, "KIA"))
                async with asyncio.timeout(1):
                    while first.users < 2:
                        await asyncio.sleep(0)
                assert first.users == 2
                waiter.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await waiter
                assert first.users == 1 and state.busy
                await pool.release(state, 0.01, None)
            assert first.users == 0
            first.expires_at = pool._next_sweep = 0
            async with pool.bind(A) as new:
                assert new.state.index == 1
        finally:
            pool.shutdown()

    asyncio.run(run())
