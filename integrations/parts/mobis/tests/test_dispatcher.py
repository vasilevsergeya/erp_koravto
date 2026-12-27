"""Offline simulations. No supplier, credentials, customers or external network."""
import asyncio
import time
from dataclasses import replace
from email.utils import formatdate
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from mobis_api import main
from mobis_api.client import MobisClient, MobisUnavailableError
from mobis_api.control import dispatch
from mobis_api.dispatcher import Dispatcher, Paused, retry_seconds, source
from mobis_api.parser import MobisBlockedError
from mobis_api.registry import Conflict, Registry

EMPTY = '<div class="nodata">no results</div>'
PRICE = ('<ul class="table-d"><li role="row"><span class="t-td">{}</span>'
         '<span class="t-td">Test</span><span class="t-td">PART</span>'
         '<span class="t-td">6,270 원</span></li></ul>')


def settings(interval=0):
    return replace(main.settings, proxies=tuple(f"http://p{i}.invalid:8000" for i in range(20)),
                   proxy_min_interval_seconds=0, global_interval_seconds=interval)


def managed(tmp_path, interval=0):
    client = MobisClient(settings(interval))
    client.pool = Registry(client, tmp_path / "pool.db")
    return client


async def mock_http(client, handler):
    for state in client.pool.states:
        original = client._make_http_client(state.proxy)
        await original.aclose()
        state.client = httpx.AsyncClient(
            event_hooks=original.event_hooks, follow_redirects=True,
            transport=httpx.MockTransport(handler), base_url="https://catalog.invalid",
        )


@pytest.mark.parametrize("overlap,expected", [(True, 600), (False, 900)])
def test_two_lists_of_150(tmp_path, overlap, expected):
    async def run():
        client = managed(tmp_path)
        counts = {"prices": 0, "inventory": 0, "warmup": 0}

        async def handler(request):
            await asyncio.sleep(0)
            params = request.url.params
            if "inText" in params:
                counts["prices"] += 1
                return httpx.Response(200, text=PRICE.format(params["inText"]))
            counts["inventory" if "ptno" in params else "warmup"] += 1
            return httpx.Response(200, text=EMPTY)

        async def batch(kind, start):
            source.set(kind)
            for i in range(start, start + 150):
                part = f"X{i:08d}"
                quotes = await client.get_prices(part)
                assert [v.price for v in quotes.values()] == ["6270", "6270"]
                if kind == "bulk":
                    assert await client.has_stock(part) is False
        try:
            await mock_http(client, handler)
            await asyncio.gather(batch("onec", 0), batch("bulk", 0 if overlap else 150))
            data = client.pool.snapshot()["dispatcher"]
            assert counts == {"prices": expected - 300, "inventory": 300, "warmup": 40}
            assert data["http_last_minute"] == expected + 40
            assert data["cache_hits"] + data["joined"] == 900 - expected
            assert data["active"] == sum(data["queued"].values()) == 0
            assert not data["paused"] and not any(s.busy for s in client.pool.states)
        finally:
            await client.aclose()
            client.pool.shutdown()
    asyncio.run(run())


def test_global_pacing_priority_cancellation_and_mass_stop():
    async def run():
        gate = Dispatcher(.04)
        await gate.enter(0)
        started = time.monotonic()
        order = []

        async def one(i, kind):
            source.set(kind)
            await gate.enter(i)
            order.append((kind, time.monotonic()))
            gate.leave(i)

        tasks = [asyncio.create_task(one(i, k)) for i, k in
                 enumerate(("service", "bulk", "ai", "onec", "onec"), 1)]
        await asyncio.sleep(0)
        tasks[-1].cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        assert [x[0] for x in order] == ["onec", "ai", "bulk", "service"]
        times = [started] + [x[1] for x in order]
        assert min(b - a for a, b in zip(times, times[1:])) >= .038
        assert not gate._waiting
        gate.leave(0)
        gate.observe(1, TimeoutError())
        gate.observe(1, TimeoutError())
        gate.observe(2, TimeoutError())
        assert not gate.paused
        waiter = asyncio.create_task(one(9, "bulk"))
        await asyncio.sleep(0)
        gate.observe(3, TimeoutError())
        with pytest.raises(Paused):
            await waiter
        assert gate.reason == "mass_errors" and not gate._waiting and not gate._active
        gate.retry_at = time.time() - 1
        assert not gate.paused
    asyncio.run(run())


@pytest.mark.parametrize("status,reason", [(401, "auth"), (429, "rate"), (503, "maintenance")])
def test_shared_denial_stops_other_sources_and_survives_restart(tmp_path, status, reason):
    async def run():
        client = managed(tmp_path, .05)
        calls = []

        async def refuse(request):
            calls.append(request.url.path)
            await asyncio.sleep(.005)
            return httpx.Response(status, headers={} if status == 401 else {"Retry-After": "720"})

        await mock_http(client, refuse)
        try:
            results = await asyncio.gather(client.get_prices("X00001"), client.has_stock("X00002"),
                                           return_exceptions=True)
            assert all(isinstance(exc, MobisUnavailableError) for exc in results)
            assert len(calls) == 1
            assert not any(r["failures"] for r in client.pool.rows)
            assert sum(bool(s.disabled) for s in client.pool.states) == (status == 401)
            assert client.dispatcher.reason == reason
            assert client.pool.lease()["reason"] == "source_" + client.dispatcher.display_reason
            assert client.pool.snapshot()["pending"] == 1
        finally:
            await client.aclose()
            client.pool.shutdown()
        client = managed(tmp_path)
        try:
            gate = client.dispatcher
            assert gate.reason == reason and gate.paused
            with pytest.raises(Conflict):
                await client.pool.check(1, 1)
            with pytest.raises(MobisUnavailableError):
                await client.get_prices("X00003")
            resume = dict(op="resume", paused_at=gate.paused_at, confirmed=True)
            with pytest.raises(ValueError):
                await dispatch(client.pool, resume, True)
            with pytest.raises(Conflict):
                await dispatch(client.pool, dict(resume, paused_at=1), False)
            if reason == "auth":
                await dispatch(client.pool, resume, False)
                assert not gate.paused
                assert sum(s.disabled == "blocked" for s in client.pool.states) == 1
            else:
                assert int(gate.retry_after()) >= 718
                with pytest.raises(Conflict):
                    await dispatch(client.pool, resume, False)
        finally:
            client.pool.shutdown()
    asyncio.run(run())


def test_old_disabled_pool_requires_confirmation_but_does_not_enable_proxies(tmp_path):
    c = managed(tmp_path)
    with c.pool.db:
        for state, row in zip(c.pool.states, c.pool.rows):
            row.update(reason="five_failures", last="blocked", last_at=time.time(), failures=5)
            c.pool.save(state)
        c.pool.db.execute("DROP TABLE source_pause")
    c.pool.shutdown()
    c = managed(tmp_path)
    assert c.dispatcher.reason == "blocked"
    assert c.dispatcher.resume({"confirmed": True, "paused_at": c.dispatcher.paused_at})
    assert all(state.disabled == "five_failures" for state in c.pool.states)
    c.pool.shutdown()
    c = managed(tmp_path)
    assert not c.dispatcher.paused
    c.pool.shutdown()


def test_explicit_and_timed_restrictions_both_apply():
    assert 597 <= retry_seconds(formatdate(time.time() + 600, usegmt=True)) <= 600
    assert retry_seconds("not-a-date") == 0
    for first in (True, False):
        gate = Dispatcher()
        if first:
            gate.pause("rate", 600)
        gate.observe(0, MobisBlockedError())
        if not first:
            gate.pause("rate", 600)
        data = {"confirmed": True, "paused_at": gate.paused_at}
        assert gate.reason == "blocked" and not gate.resume(data)
        gate.retry_at = time.time() - 1
        assert gate.snapshot(type("Cache", (), dict(hits=0, joined=0)))["retry_at"] is None
        assert gate.paused and gate.resume(data)


def test_api_source_labels_cache_age_and_pause_headers(monkeypatch):
    monkeypatch.setattr(main, "settings", settings())
    monkeypatch.delenv("MOBIS_POOL_DIR", raising=False)
    monkeypatch.delenv("ERP_MOBIS_PRICING_URL", raising=False)
    seen = []

    async def lookup(*args):
        seen.append(source.get())
        return EMPTY

    with TestClient(main.app, base_url="http://mobis:8000") as client:
        c = main.app.state.mobis_client
        c._get_once = AsyncMock(side_effect=lookup)
        auth = (main.settings.auth_username, main.settings.auth_password)
        price = "/api/v1/parts/XX1001/price"
        response = client.get(price, auth=auth, headers={"X-Mobis-Source": "bulk"})
        assert response.status_code == 200 and int(response.headers["age"]) <= 2
        assert seen == ["bulk", "bulk"]
        client.get("https://public.invalid/api/v1/parts/XX1002/price", auth=auth,
                   headers={"X-Mobis-Source": "bulk"})
        assert seen[-2:] == ["onec", "onec"]
        c.dispatcher.pause("rate", 600)
        assert client.get(price, auth=auth).status_code == 200
        error = client.get("/internal/assistant/parts/XX1001/availability", auth=auth)
        assert error.status_code == 503 and int(error.headers["retry-after"]) >= 599
        assert error.json()["detail"] == "Mobis access restricted"
        assert len(seen) == 4


def test_admin_checks_every_slot_once_after_a_denial_without_resuming(tmp_path):
    async def run():
        client = managed(tmp_path)
        pool = client.pool
        seen = []
        # Running a diagnostic must not clear a pre-existing, independent pause.
        client.dispatcher.pause("blocked")
        blocked = {1, 7, 17}
        await pool.change("disable", 8, {"revision": 1})
        try:
            def handler(slot):
                async def answer(req):
                    seen.append((slot, req.url.path))
                    if req.url.path == "/simple_search_part.do":
                        return httpx.Response(200, text="<html>Catalogue</html>")
                    assert req.url.path == "/simple_search_partLoad_v2.do"
                    assert req.url.params["inText"] == "58310G7A30"
                    if slot == 1:
                        return httpx.Response(403)
                    if slot in blocked:
                        return httpx.Response(200, text='<input id="black" value="Y">')
                    return httpx.Response(200, text=PRICE.format("58310G7A30"))
                return answer

            for slot, state in enumerate(pool.states, 1):
                original = client._make_http_client(state.proxy)
                await original.aclose()
                state.client = httpx.AsyncClient(
                    event_hooks=original.event_hooks, transport=httpx.MockTransport(handler(slot)),
                    base_url="https://catalog.invalid",
                )
            for i, row in enumerate(pool.rows, 1):
                data = await dispatch(pool, {"op": "check", "id": i, "revision": row["revision"]}, False)
                assert data["dispatcher"]["paused"]
                assert data["dispatcher"]["manual_check_allowed"]
                assert row["health"] == ("blocked" if i in blocked else "ok")
                assert not pool.states[i - 1].busy
                assert not client.dispatcher.permits(i - 1)
                if i == 1:
                    paused_at = client.dispatcher.paused_at
                    with pytest.raises(Conflict):
                        await dispatch(pool, {"op": "check", "id": 1, "revision": 1}, False)
                    with pytest.raises(MobisUnavailableError):
                        await client.get_prices("58310G7A30")
                    with pytest.raises(Conflict):
                        await pool.check(2, 1)
                    with pytest.raises(ValueError):
                        await dispatch(pool, {"op": "check", "id": 2, "revision": 1}, True)
            assert paused_at == client.dispatcher.paused_at
            assert pool.states[7].disabled == "manual"
            assert {r["id"] for r in pool.rows if r["reason"] == "blocked"} == blocked
            assert {s.index + 1 for s in pool.states if s.disabled} == blocked | {8}
            assert client.pool.snapshot()["pending"] == 5  # manual disable + existing pause + three new denials
            assert [i for i, path in seen if "Load" in path] == list(range(1, 21))
            assert len(seen) == 40
            assert client.cache.hits == client.cache.joined == 0
            assert data["dispatcher"]["active"] == 0
        finally:
            await client.aclose()
            pool.shutdown()
    asyncio.run(run())


@pytest.mark.parametrize("status,headers", [
    (429, {}), (503, {"Retry-After": "720"}), (403, {"Retry-After": "720"}), (401, {}),
])
def test_admin_diagnostics_respect_provider_wide_limits(tmp_path, status, headers):
    async def run():
        c = managed(tmp_path)
        seen = []

        async def answer(req):
            seen.append(req.url.path)
            return httpx.Response(status, headers=headers)

        try:
            c.dispatcher.pause("blocked")
            await mock_http(c, answer)
            data = await dispatch(c.pool, {"op": "check", "id": 1, "revision": 1}, False)
            assert data["dispatcher"]["paused"]
            assert not data["dispatcher"]["manual_check_allowed"]
            if headers:
                assert data["dispatcher"]["retry_at"] > time.time() + 700
            with pytest.raises(Conflict):
                await dispatch(c.pool, {"op": "check", "id": 2, "revision": 1}, False)
            assert len(seen) == 1 and not any(s.busy for s in c.pool.states)
        finally:
            await c.aclose()
            c.pool.shutdown()
        c = managed(tmp_path)
        try:
            assert not c.dispatcher.manual_check_allowed
        finally:
            c.pool.shutdown()
    asyncio.run(run())


def test_no_false_positive_or_rotation_change_on_manual_check(tmp_path):
    async def run():
        c = managed(tmp_path)
        try:
            c.dispatcher.pause("blocked")
            c._get_once = AsyncMock(side_effect=[EMPTY, PRICE.format("58310G7A30")])
            with c.pool.db:
                c.pool.disable(c.pool.states[1], "three_failures")
                c.pool.save(c.pool.states[1])
            disabled = c.pool.rows[1]
            original = disabled["retry_at"]
            for i in [1, 2]:
                await dispatch(c.pool, dict(op="check", id=i, revision=c.pool.rows[i-1]["revision"]), False)
            assert c.pool.rows[0]["health"] == "response"
            assert c.pool.rows[0]["check_detail"] == "no_match"
            assert disabled["check_detail"] == "price"
            assert disabled["health"] == "ok" and disabled["reason"] == "three_failures"
            assert disabled["retry_at"] == original
            assert c.dispatcher.paused
        finally:
            c.pool.shutdown()
    asyncio.run(run())


def test_existing_denials_are_excluded_on_startup_until_price_confirmed(tmp_path):
    async def run():
        c = managed(tmp_path)
        refused = time.time() - 600
        denied = {1, 6, 7}
        with c.pool.db:
            for state, row in zip(c.pool.states, c.pool.rows):
                row.pop("blocked")
                code = "blocked" if row["id"] in denied else "ok"
                row.update(health=code, last=code, checked_at=refused, last_at=refused)
                c.pool.save(state)
        c.pool.shutdown()
        for _ in range(2):
            c = managed(tmp_path)
            p = c.pool
            try:
                status = await dispatch(p, {"op": "status"}, True)
                assert status["active"] == 17 and not c.dispatcher.paused
                assert {r["id"] for r in p.rows if r["reason"] == "blocked"} == denied
                assert p.snapshot()["pending"] == 0
                assert all(p.rows[i - 1]["retry_at"] == refused + 1800 for i in denied)
                assert all(p.rows[i - 1]["revision"] == 2 for i in denied)
                assert {p._next_proxy(time.monotonic()).index + 1 for _ in range(34)} == (
                    set(range(1, 21)) - denied
                )
                with pytest.raises(Conflict):
                    await p.change("enable", 1, {"revision": 2})
            finally:
                p.shutdown()
        c = managed(tmp_path)
        try:
            c._get_once = AsyncMock(return_value=PRICE.format("58310G7A30"))
            result = await dispatch(c.pool, dict(op="check", id=1, revision=2), False)
            assert result["proxies"][0]["reason"] == ""
            assert result["proxies"][0]["retry_at"] is None
            assert result["proxies"][0]["check_detail"] == "price"
        finally:
            c.pool.shutdown()
        c = managed(tmp_path)
        assert {r["id"] for r in c.pool.rows if r.get("blocked")} == {6, 7}
        c.pool.shutdown()
    asyncio.run(run())


@pytest.mark.parametrize("manual", [True, False])
def test_denial_needs_fresh_price_from_same_proxy(tmp_path, manual):
    async def run():
        c = managed(tmp_path)
        p = c.pool
        row, state = p.rows[0], p.states[0]
        try:
            c._get_once = AsyncMock(side_effect=MobisBlockedError())
            with pytest.raises(MobisUnavailableError):
                await c.get_prices("X00003", "KIA")
            assert c._get_once.await_count == 1
            assert row["blocked"] and state.disabled == row["reason"] == "blocked"
            assert row["failures"] == 0 and 1795 < row["retry_at"] - time.time() <= 1800
            assert not c.dispatcher.paused
            if manual:
                c.dispatcher.pause("blocked")
            with pytest.raises(Conflict):
                await p.check(1, row["revision"], manual=manual)
            state.denied_until = 0
            c._get_once = AsyncMock(side_effect=[
                EMPTY, PRICE.format("XX9000"), PRICE.format("58310G7A30").replace("6,270", "-"),
                PRICE.format("58310G7A30").replace("6,270", "0"), TimeoutError(), PRICE.format("58310G7A30"),
            ])
            for expected in ["response", "response", "response", "response", "timeout"]:
                row["retry_at"] = time.time() - 1
                assert await p.check(1, row["revision"], manual=manual) == expected
                assert row["blocked"] and state.disabled == "blocked"
                assert row["retry_at"] > time.time() + 1795
                with pytest.raises(Conflict):
                    await p.change("enable", 1, {"revision": row["revision"]})
            assert await p.check(1, row["revision"], manual=manual) == "ok"
            assert not state.disabled and not row["blocked"] and not row["retry_at"]
            assert c.dispatcher.paused is manual
            assert c._get_once.await_count == 6
            for call in c._get_once.await_args_list:
                assert call.args[1]["inText"] == "58310G7A30" and call.args[-1] == state.proxy
        finally:
            p.shutdown()
    asyncio.run(run())


def test_scheduled_recovery_respects_gate_and_never_uses_expiry_as_success(tmp_path, monkeypatch):
    async def run():
        c = managed(tmp_path)
        p = c.pool
        state, row = p.states[0], p.rows[0]
        try:
            c._get_once = AsyncMock(side_effect=[MobisBlockedError(), EMPTY, PRICE.format("58310G7A30")])
            await p.check(1, row["revision"], manual=True)
            assert not c.dispatcher.paused
            c.dispatcher.pause("blocked")
            state.denied_until = 0
            row["retry_at"] = time.time() - 1
            tick = 0

            async def clock(seconds):
                nonlocal tick
                tick += 1
                assert seconds == 15
                if tick == 2:
                    assert c._get_once.await_count == 1 and state.disabled == "blocked"
                    assert c.dispatcher.resume(dict(confirmed=True, paused_at=c.dispatcher.paused_at))
                if tick == 3:
                    assert c._get_once.await_count == 2 and state.disabled == "blocked"
                    assert row["retry_at"] > time.time() + 1795
                    row["retry_at"] = time.time() - 1
                if tick == 4:
                    raise asyncio.CancelledError

            monkeypatch.setattr(asyncio, "sleep", clock)
            with pytest.raises(asyncio.CancelledError):
                await p.recover()
            assert not state.disabled and not row["blocked"] and row["retry_at"] is None
            assert c._get_once.await_count == 3
        finally:
            p.shutdown()
    asyncio.run(run())
