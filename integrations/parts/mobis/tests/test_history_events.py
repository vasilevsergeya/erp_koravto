"""Offline regression tests for request attribution at the HTTPX transport boundary."""

import asyncio
from contextlib import asynccontextmanager

import httpx
import pytest
from test_dispatcher import EMPTY, PRICE, managed
from test_parallel_pages import html

from mobis_api.client import MobisUnavailableError
from mobis_api.control import dispatch
from mobis_api.events import lookup
from mobis_api.history import History


@asynccontextmanager
async def recorded(tmp_path, handler):
    client = managed(tmp_path)
    history = client.history = client.cache.history = History(tmp_path / "events.db")
    await history.start()
    try:
        # A failed attempt drops the HTTP client. Also mock its replacements.
        factory = client._make_http_client

        def offline(proxy):
            return httpx.AsyncClient(
                event_hooks=factory(proxy).event_hooks,
                follow_redirects=True,
                transport=httpx.MockTransport(handler),
                base_url="https://catalog.invalid",
            )

        client._make_http_client = offline
        yield client
        assert history.dropped == 0
    finally:
        await client.aclose()
        await history.close()
        client.pool.shutdown()


def test_history_redirects_and_pages_are_actual_network_exchanges(tmp_path):
    async def run():
        requests = []

        async def handler(req):
            requests.append(req)
            if "ptno" not in req.url.params:
                if req.url.path == "/entry":
                    return httpx.Response(200, text=EMPTY)
                return httpx.Response(
                    302, headers={"Location": "/entry?private=SECRET"}
                )
            return httpx.Response(
                200, text=html(req.url.params["pageIndex"], "K", last=3)
            )

        async with recorded(tmp_path, handler) as client:
            with lookup("public", "stores"):
                await client.get_stores("p-10001", "KIA")
            rows = (await client.history.query(phase="http"))["items"][::-1]
            assert len(requests) == len(rows) == 9
            assert len({r["request_id"] for r in rows}) == 1
            assert all(r["part_number"] == "P10001" for r in rows)
            assert "SECRET" not in str(rows) and "Seoul" not in str(rows)
            for i, row in enumerate(rows):
                assert row["page"] == row["proxy_id"] == 1 + i // 3
                assert row["attempt"] == 1
                assert row["phase"] == ("redirect", "warmup", "request")[i % 3]
                assert row["http_status"] == (302, 200, 200)[i % 3]

    asyncio.run(run())


def test_retry_network_timeouts_and_redaction(tmp_path):
    async def run():
        async def answer(req):
            if "inText" in req.url.params:
                raise httpx.ReadTimeout("private message")
            return httpx.Response(200, text=EMPTY)

        async with recorded(tmp_path, answer) as client:
            with lookup("bulk", "price"), pytest.raises(MobisUnavailableError):
                await client.get_prices("P87871", "HYUNDAI")
            failures = (await client.history.query(result="error"))["items"]
            assert "private message" not in str(failures)
            assert [r["attempt"] for r in failures if r["phase"] == "request"] == [
                3,
                2,
                1,
            ]
            assert all(
                r["result"] == "timeout" and not r["http_status"]
                for r in failures
                if r["phase"] == "request"
            )
            assert len({r["request_id"] for r in failures}) == 1

    asyncio.run(run())


def test_stock_manual_and_auto_checks_have_distinct_sources(tmp_path):
    async def run():
        async def supplier(req):
            number = req.url.params.get("inText")
            return httpx.Response(
                200,
                text=PRICE.format(number)
                if number
                else '<div class="nodata">검색된 보유점이 없습니다</div>',
            )

        async with recorded(tmp_path, supplier) as client:
            r = await dispatch(
                client.pool, {"op": "stock", "part_number": "P12345"}, True
            )
            assert r["status"] == "ok"
            for index, manual in [(2, True), (3, False)]:
                await client.pool.check(index, 1, manual=manual)
            items = (await client.history.query(phase="request"))["items"]
            assert [(r["source"], r["operation"], r["result"]) for r in items] == [
                ("auto", "check", "ok"),
                ("manual", "check", "ok"),
                ("stock", "stock", "empty"),
                ("stock", "stock", "empty"),
            ]
            assert len({r["request_id"] for r in items}) == 3
            assert {r["brand"] for r in items[-2:]} == {"HYUNDAI", "KIA"}

    asyncio.run(run())


def test_simultaneous_join_and_pause_do_not_duplicate_calls(tmp_path):
    async def run():
        seen = []
        entered = asyncio.Event()
        resume = asyncio.Event()

        async def handler(req):
            seen.append(req)
            if "inText" in req.url.params:
                entered.set()
                await resume.wait()
            return httpx.Response(200, text=EMPTY)

        async with recorded(tmp_path, handler) as client:

            async def price(origin):
                with lookup(origin, "price"):
                    return await client.get_brand_price("P10002", "KIA")

            task = asyncio.create_task(price("ai"))
            await entered.wait()
            follower = asyncio.create_task(price("public"))
            await asyncio.sleep(0)
            resume.set()
            await asyncio.gather(task, follower)
            client.dispatcher.pause("rate", 300)
            with lookup("bulk", "price"), pytest.raises(MobisUnavailableError):
                await client.get_prices("P10003", "KIA")
            rows = (await client.history.query())["items"]
            assert len(seen) == 2
            assert [(r["source"], r["phase"]) for r in rows] == [
                ("bulk", "skipped"),
                ("public", "joined"),
                ("ai", "request"),
                ("ai", "warmup"),
            ]
            assert rows[0]["result"] == "paused"
            assert all(
                r["http_status"] is None and r["proxy_id"] is None for r in rows[:2]
            )

    asyncio.run(asyncio.wait_for(run(), 5))
