"""A refused continuation must stop the lookup even when page one succeeded."""
import asyncio

import httpx
import pytest

from mobis_api.client import MobisUnavailableError
from test_dispatcher import EMPTY, managed, mock_http
from test_parallel_pages import html


def test_denial_on_another_slot_stops_waiters_and_later_calls(tmp_path):
    async def run():
        client = managed(tmp_path)
        reached, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def answer(path, params, referer, proxy):
            page = params["pageIndex"]
            calls.append((params["hkgb"], page, proxy))
            if page == 2:
                reached.set()
                await release.wait()
                return '<input id="black" value="Y">'
            return html(page, params["hkgb"], last=3)

        client._get_once = answer
        try:
            stores = asyncio.create_task(client.get_stores("P10001", "KIA"))
            await reached.wait()
            price = asyncio.create_task(client.get_prices("p10-001", "KIA"))
            other = asyncio.create_task(client.get_stores("P10 001", "HYUNDAI"))
            while client.pool._routes["P10001"].users < 3:
                await asyncio.sleep(0)
            release.set()
            results = await asyncio.gather(stores, price, other, return_exceptions=True)
            assert all(isinstance(e, MobisUnavailableError) and not e.retryable for e in results)
            with pytest.raises(MobisUnavailableError) as later:
                await client.get_stores("P10001")
            assert not later.value.retryable
            assert [(brand, page) for brand, page, _ in calls] == [("K", 1), ("K", 2)]
            first, second = [proxy for _, _, proxy in calls]
            assert first != second
            assert [s.proxy for s in client.pool.states if s.disabled] == [second]
            assert not client.dispatcher.paused
            assert not client.cache._entries and not client.cache._flights
            assert not any(s.busy for s in client.pool.states)
        finally:
            release.set()
            await client.aclose()
            client.pool.shutdown()

    asyncio.run(asyncio.wait_for(run(), 5))


@pytest.mark.parametrize("status", [403, 429])
def test_http_refusal_stops_both_brands_at_first_denied_page(tmp_path, status):
    async def run():
        client = managed(tmp_path)
        pages = []

        async def answer(request):
            params = request.url.params
            if "ptno" not in params:
                return httpx.Response(200, text=EMPTY)
            page = int(params["pageIndex"])
            pages.append(page)
            if page == 2:
                return httpx.Response(status, headers={"Retry-After": "720"} if status == 429 else {})
            return httpx.Response(200, text=html(page, params["hkgb"], last=3))

        try:
            await mock_http(client, answer)
            with pytest.raises(MobisUnavailableError) as refused:
                await client.get_stores("P10001")
            assert pages in ([1, 2], [1, 1, 2])
            assert not client.cache._entries and not client.cache._flights
            assert not any(s.busy for s in client.pool.states)
            if status == 429:
                assert client.dispatcher.reason == "rate"
                assert int(client.dispatcher.retry_after()) >= 719
                before = pages.copy()
                with pytest.raises(MobisUnavailableError):
                    await client.get_stores("P10002")
                assert pages == before
            else:
                assert not refused.value.retryable and not client.dispatcher.paused
                assert sum(r["reason"] == "blocked" for r in client.pool.rows) == 1
        finally:
            await client.aclose()
            client.pool.shutdown()

    asyncio.run(asyncio.wait_for(run(), 5))


def test_full_list_counts_pages_once_and_keeps_unavailable_slots_idle(tmp_path):
    async def run():
        client = managed(tmp_path)
        try:
            for slot in client.pool.states[11:]:
                slot.disabled = "manual"

            async def answer(path, params, referer, proxy):
                return html(params["pageIndex"], params["hkgb"], last=40)

            client._get_once = answer
            for _ in range(2):
                result = await client.get_stores("P10001", "KIA")
                assert [s.name for s in result["KIA"]] == [f"K-{i}" for i in range(1, 41)]
            records = client.pool.rows
            assert [r["ok"] for r in records] == [4] * 7 + [3] * 4 + [0] * 9
            assert sum(r["total"] for r in records) == 40
            assert all(r["failed"] == 0 for r in records)
            assert all(not s.busy for s in client.pool.states)
        finally:
            await client.aclose()
            client.pool.shutdown()

    asyncio.run(asyncio.wait_for(run(), 5))
