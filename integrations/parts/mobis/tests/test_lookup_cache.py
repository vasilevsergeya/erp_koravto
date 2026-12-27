"""Only stub data. No network, proxy pool or customer credentials required."""

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from mobis_api import cache
from mobis_api.client import MobisClient, MobisUnavailableError
from mobis_api.config import load_settings
from mobis_api.parser import ParsedPrice, ParsedStore

PART = "877112K000"
PRICE = ParsedPrice(PART, None, "MOULDING", "6270")
EMPTY = '<div class="nodata">no results</div>'
STORE = ParsedStore("Dealer", "A", "Seoul", None)


def client(tmp_path):
    settings = replace(
        load_settings(tmp_path / "test.ini"),
        proxy_min_interval_seconds=0, proxy_cooldown_seconds=0, request_attempts=1,
    )
    return MobisClient(settings)


def test_ttl_is_per_brand_and_records_original_observation(monkeypatch, tmp_path):
    now = 100.0
    monkeypatch.setattr(cache, "monotonic", lambda: now)

    async def run():
        nonlocal now
        c = client(tmp_path)
        c._collect_with_retry = AsyncMock(side_effect=[PRICE, None, None, PRICE])
        ages = []
        cache.evidence_age.set(ages)
        assert await c.get_prices("87711-2k000", "KIA") == {"KIA": PRICE}
        now += 1
        assert await c.get_prices(PART) == {"KIA": PRICE, "HYUNDAI": None}
        assert sorted(ages) == [100, 100, 101]
        assert c._collect_with_retry.await_count == 2
        now += 3 * 3600 - 1
        await c.get_prices(PART)
        assert c._collect_with_retry.await_count == 2
        now += 1
        await c.get_prices(PART)
        assert c._collect_with_retry.await_count == 3
        assert c._collect_with_retry.await_args.args[1]["hkgb"] == "H"
        now = 100 + 6 * 3600
        await c.get_prices(PART)
        assert c._collect_with_retry.await_count == 4
        assert c._collect_with_retry.await_args.args[1]["hkgb"] == "K"

    asyncio.run(run())


def test_error_and_incomplete_price_do_not_poison_cache(tmp_path):
    async def run():
        c = client(tmp_path)
        c._collect_with_retry = AsyncMock(side_effect=[
            MobisUnavailableError("deferred"), replace(PRICE, price=None), PRICE,
        ])
        with pytest.raises(MobisUnavailableError):
            await c.get_brand_price(PART, "KIA")
        assert not c.cache._entries and not c.cache._flights
        assert (await c.get_brand_price(PART, "KIA")).price is None
        assert (await c.get_brand_price(PART, "KIA")).price == "6270"
        assert not c.cache.hits

    asyncio.run(run())


def test_no_false_absence_and_single_page_reuse_for_both_brands(monkeypatch, tmp_path):
    now = 500.0
    monkeypatch.setattr(cache, "monotonic", lambda: now)

    async def run():
        nonlocal now
        c = client(tmp_path)
        c._get_once = AsyncMock(side_effect=[EMPTY, "<html>unknown</html>", EMPTY, EMPTY, EMPTY])
        with pytest.raises(MobisUnavailableError):
            await c.has_stock(PART)
        assert not await c.has_stock(PART)
        assert c._get_once.await_count == 3
        now += 1799.99
        ages = []
        cache.evidence_age.set(ages)
        assert await c.get_stores(PART) == {"KIA": [], "HYUNDAI": []}
        assert ages == [500.0, 500.0]
        assert c._get_once.await_count == 3
        now += 0.01
        assert not await c.has_stock(PART)
        assert c._get_once.await_count == 5

    asyncio.run(run())


def test_cancelling_initiator_keeps_followers_and_their_age(monkeypatch, tmp_path):
    monkeypatch.setattr(cache, "monotonic", lambda: 130.0)

    async def run():
        c = client(tmp_path)
        started, release = asyncio.Event(), asyncio.Event()

        async def hold(*args):
            started.set()
            await release.wait()
            return EMPTY

        c._get_once = AsyncMock(side_effect=hold)
        initiating = []
        cache.evidence_age.set(initiating)
        first = asyncio.create_task(c.get_brand_price(PART, "KIA"))
        await started.wait()
        following = []
        cache.evidence_age.set(following)
        second = asyncio.create_task(c.get_brand_price(PART, "KIA"))
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert not c.cache._entries
        release.set()
        assert await second is None
        assert following == [130.0] and not initiating
        assert c._get_once.await_count == c.cache.joined == 1
        assert not c.cache._flights

    asyncio.run(run())


def test_last_waiter_cancels_nested_work_and_releases_proxy(tmp_path):
    async def run():
        c = client(tmp_path)
        started = asyncio.Event()

        async def hold(*args):
            started.set()
            await asyncio.Event().wait()

        c._get_once = hold
        initial_tasks = asyncio.all_tasks()
        task = asyncio.create_task(c.get_stores(PART))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not c.cache._flights and not c.cache._entries and not c.cache._collecting
        assert not any(state.busy for state in c.pool.states)
        assert asyncio.all_tasks() == initial_tasks

    asyncio.run(run())


@pytest.mark.parametrize("short_first", [False, True])
def test_share_page_one_and_completed_lists_without_aliasing(tmp_path, short_first):
    async def run():
        c = client(tmp_path)
        started, release, paginating, finish = (asyncio.Event() for _ in range(4))

        async def query(path, params, *args):
            if params["pageIndex"] == 1:
                started.set()
                await release.wait()
                return [STORE], 2
            paginating.set()
            await finish.wait()
            return [replace(STORE, name="B")], 1

        c._collect_with_retry = AsyncMock(side_effect=query)
        first = c.has_stock(PART)
        full = c.get_brand_stores(PART, "HYUNDAI")
        a = asyncio.create_task(first if short_first else full)
        await started.wait()
        b = asyncio.create_task(full if short_first else first)
        other = asyncio.create_task(c.get_brand_stores(PART, "HYUNDAI"))
        await asyncio.sleep(0)
        release.set()
        await paginating.wait()
        assert await asyncio.wait_for(a if short_first else b, 1)
        assert await asyncio.wait_for(c.has_stock(PART), 1)
        finish.set()
        result = await (b if short_first else a)
        assert [r.name for r in result] == ["A", "B"]
        result.clear()
        assert len(await other) == 2
        assert (await c.get_brand_stores(PART, "HYUNDAI", first_page_only=True)) == [STORE]
        assert len(await c.get_brand_stores(PART, "HYUNDAI")) == 2
        assert c._collect_with_retry.await_count == 2
        assert c.cache.hits + c.cache.joined == 7
        assert not c.cache._flights and not c.cache._collecting

    asyncio.run(asyncio.wait_for(run(), 2))


def test_cached_first_page_never_gets_mixed_with_new_pages(tmp_path):
    async def run():
        c = client(tmp_path)
        c._collect_with_retry = AsyncMock(side_effect=[
            ([STORE], 2), ([replace(STORE, name="New")], 2), ([replace(STORE, name="B")], 1),
        ])
        assert await c.has_stock(PART)
        rows = await c.get_brand_stores(PART, "HYUNDAI")
        assert [r.name for r in rows] == ["New", "B"]
        assert [call.args[1]["pageIndex"] for call in c._collect_with_retry.await_args_list] == [1, 1, 2]

    asyncio.run(run())


@pytest.mark.parametrize("failure", ["error", "cap", "early_empty"])
def test_failed_or_truncated_list_never_cached_as_a_full_result(tmp_path, failure):
    async def run():
        c = client(tmp_path)
        effects = [([STORE], 2)]
        if failure == "error":
            effects.append(MobisUnavailableError("unavailable"))
        elif failure == "cap":
            c.settings = replace(c.settings, max_store_pages=1)
        else:
            effects.append(([], 1))
        c._collect_with_retry = AsyncMock(side_effect=effects + [([], 1)])
        if failure == "error":
            with pytest.raises(MobisUnavailableError):
                await c.get_brand_stores(PART, "HYUNDAI")
        else:
            assert await c.get_brand_stores(PART, "HYUNDAI") == [STORE]
        assert not c.cache._entries and not c.cache._flights and not c.cache._collecting
        assert await c.get_brand_stores(PART, "HYUNDAI") == []

    asyncio.run(run())


def test_weighted_lru_and_oversized_results():
    async def run():
        shared = cache.LookupCache(capacity=2)
        fetch = AsyncMock(return_value=None)
        for part in ("A", "B", "A", "C", "A", "B"):
            await shared.price(part, "KIA", fetch)
        assert fetch.await_count == 4 and shared.hits == 2
        pages = AsyncMock(return_value=([STORE] * 1000, 1))
        for _ in range(2):
            assert len(await shared.stores(PART, "KIA", False, 10, pages)) == 1000
        assert pages.await_count == 2 and shared._size <= 2

    asyncio.run(run())
