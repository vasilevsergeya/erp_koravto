"""Supplier responses are synthetic. No external traffic or delivery of alerts."""
import asyncio
import time
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from mobis_api import main
from mobis_api.client import MobisUnavailableError
from mobis_api.control import dispatch
from mobis_api.parser import MobisBlockedError
from mobis_api.registry import Registry
from test_dispatcher import EMPTY, PRICE, managed, mock_http, settings


@pytest.mark.parametrize("refusal", ["warmup", "http", "flag"])
def test_failed_part_is_not_replayed_and_other_queued_work_finishes(tmp_path, refusal):
    async def run():
        c = managed(tmp_path, .02)
        calls = []

        async def handler(req):
            number = req.url.params.get("inText")
            calls.append(number)
            if refusal == "warmup" and len(calls) == 1:
                return httpx.Response(403)
            if not number:
                return httpx.Response(200, text=EMPTY)
            if number == "P10001":
                return (httpx.Response(403) if refusal == "http" else
                        httpx.Response(200, text='<input id="black" value="Y">'))
            return httpx.Response(200, text=PRICE.format(number))

        try:
            await mock_http(c, handler)
            first, second = await asyncio.gather(c.get_prices("P10001"), c.get_prices("P10002"),
                                                 return_exceptions=True)
            assert isinstance(first, MobisUnavailableError) and not first.retryable
            assert second["KIA"].price == second["HYUNDAI"].price == "6270"
            assert calls.count("P10001") == (0 if refusal == "warmup" else 1)
            assert calls.count("P10002") == 2
            assert not c.dispatcher.paused
            assert [r["id"] for r in c.pool.rows if r["reason"]] == [1]
            assert c.pool.snapshot()["pending"] == 1
            alert = c.pool.lease()
            assert alert["reason"] == "blocked" and alert["proxy"] == 1
            previous = len(calls)
            with pytest.raises(MobisUnavailableError, match="Mobis request denied"):
                await c.get_stores("P10001")
            assert len(calls) == previous
        finally:
            await c.aclose()
            c.pool.shutdown()

        c = managed(tmp_path)
        try:
            assert not c.dispatcher.paused and c.pool.states[0].disabled == "blocked"
            assert c.pool.snapshot()["pending"] == 1
            assert c.pool._next_proxy(time.monotonic()).index == 1
        finally:
            c.pool.shutdown()
    asyncio.run(run())


def test_three_scheduled_denials_leave_seventeen_active(tmp_path, monkeypatch):
    async def run():
        c = managed(tmp_path)
        p = c.pool
        denied = [1, 6, 7]
        try:
            c._get_once = AsyncMock(side_effect=MobisBlockedError())
            for i in denied:
                await dispatch(p, dict(op="check", id=i, revision=1), False)
                p.states[i-1].denied_until = 0
                p.rows[i-1]["retry_at"] = time.time() - 10 + i
            assert not c.dispatcher.paused and p.snapshot()["pending"] == 3
            c._get_once.reset_mock()

            ticks = 0

            async def clock(seconds):
                nonlocal ticks
                ticks += 1
                assert seconds == 15 and not c.dispatcher.paused
                if ticks == 4:
                    raise asyncio.CancelledError
            with monkeypatch.context() as m:
                m.setattr(asyncio, "sleep", clock)
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(p.recover(), timeout=1)
            assert [a.args[-1] for a in c._get_once.await_args_list] == [p.states[i-1].proxy for i in denied]
            assert not c.dispatcher.paused and p.snapshot()["pending"] == 3
            assert all(p.rows[i-1]["retry_at"] > time.time() + 1795 for i in denied)
            assert (await dispatch(p, {"op":"status"}, True))["active"] == 17
            c._get_once = AsyncMock(return_value=PRICE.format("P10002"))
            assert (await c.get_prices("P10002", "KIA"))["KIA"].price == "6270"
            assert c._get_once.await_args.args[-1] == p.states[1].proxy
        finally:
            p.shutdown()
    asyncio.run(run())


@pytest.mark.parametrize("path", ["/api/v1/parts/P10001/price", "/api/v1/parts/P10001/stores",
                                  "/internal/assistant/parts/P10001/availability"])
def test_api_isolated_denial_does_not_instruct_callers_to_retry(tmp_path, monkeypatch, path):
    monkeypatch.setattr(main, "settings", settings())
    monkeypatch.delenv("MOBIS_POOL_DIR", raising=False)
    monkeypatch.delenv("ERP_MOBIS_PRICING_URL", raising=False)
    with TestClient(main.app, base_url="http://mobis:8000") as api:
        c = main.app.state.mobis_client
        c.pool = api.portal.call(Registry, c, tmp_path / "pool.db")
        try:
            c._get_once = AsyncMock(side_effect=MobisBlockedError())
            auth = (main.settings.auth_username, main.settings.auth_password)
            response = api.get(path, auth=auth)
            assert response.status_code == 503
            assert response.json() == {"detail": "Mobis request denied"}
            assert "Retry-After" not in response.headers and c._get_once.await_count == 1
            assert not c.dispatcher.paused
            c._get_once = AsyncMock(return_value=EMPTY)
            assert api.get(path.replace("P10001", "P10002"), auth=auth).status_code == 200
        finally:
            api.portal.call(c.pool.shutdown)


def test_independent_failures_on_three_working_slots_still_stop_mass_requests(tmp_path):
    async def run():
        c = managed(tmp_path)
        try:
            c._get_once = AsyncMock(side_effect=MobisBlockedError())
            for i in range(3):
                assert not c.dispatcher.paused
                with pytest.raises(MobisUnavailableError, match="Mobis request denied"):
                    await c.get_prices(f"P1000{i}", "KIA")
            assert c.dispatcher.reason == "mass_errors" and c.dispatcher.paused
            assert 295 <= int(c.dispatcher.retry_after()) <= 300
            assert c._get_once.await_count == 3
        finally:
            c.pool.shutdown()
    asyncio.run(run())


@pytest.mark.parametrize("status", [403, 200])
def test_denial_with_supplier_deadline_is_not_an_individual_failure(tmp_path, status):
    async def run():
        c = managed(tmp_path)
        try:
            async def answer(req):
                return httpx.Response(status, headers={"Retry-After": "720"},
                                      text='<input id="black" value="Y">')
            await mock_http(c, answer)
            await c.pool.check(1, 1, manual=True)
            assert c.dispatcher.paused and not c.dispatcher.manual_check_allowed
            assert c.dispatcher.retry_at >= time.time() + 715
            assert c.pool.snapshot()["pending"] == 1
            assert c.pool.lease()["reason"] == "source_blocked"
            with pytest.raises(MobisUnavailableError, match="Mobis access restricted"):
                await c.get_prices("P10002")
        finally:
            await c.aclose()
            c.pool.shutdown()
    asyncio.run(run())
