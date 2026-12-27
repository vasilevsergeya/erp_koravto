import asyncio
import hashlib
import json
import time
from dataclasses import replace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from mobis_api import main, relay
from mobis_api.client import MobisClient, MobisClientError, MobisUnavailableError
from mobis_api.control import control, stock, dispatch
from mobis_api.parser import MobisBlockedError
from mobis_api.registry import Registry, Conflict

NO_STORE = '<div class="nodata">검색된 보유점이 없습니다</div>'
EMPTY = '<div class="nodata">검색된 부품이 없습니다.</div>'


def settings():
    return replace(
        main.settings,
        proxies=tuple(
            f"socks5h://user:writeonly@proxy.example:{8001 + i}" for i in range(20)
        ),
    )


def managed(tmp_path, **changes):
    c = MobisClient(replace(settings(), **changes))
    c.pool = Registry(c, tmp_path / "pool.db")
    return c


def test_three_consecutive_failures_stop_both_brands_before_lookup_limit(tmp_path):
    async def run():
        c = managed(tmp_path, proxy_min_interval_seconds=0)
        seen = []

        async def error(*args):
            seen.append(args[-1])
            await asyncio.sleep(0.001)
            raise MobisClientError("Timeout")

        c._get_once = error
        for method, number in [(c.get_prices, "877112K000"), (c.get_stores, "877112K001")]:
            with pytest.raises(MobisUnavailableError):
                await method(number)
        answer = await stock(c, "877112K002")
        assert c.settings.request_attempts == 5
        assert seen == [proxy for proxy in c.settings.proxies[:2] for _ in range(3)] + [c.settings.proxies[2]]
        assert c.dispatcher.reason == "mass_errors"
        assert answer["kia"] is None and answer["hyundai"] is None
        assert sum(d["attempts"] for d in answer["details"].values()) == 1
        assert not any(s.busy for s in c.pool.states)
        assert [t["failures"] for t in c.pool.rows] == [3, 3, 1] + [0] * 17
        assert [s.disabled for s in c.pool.states[:3]] == ["three_failures", "three_failures", ""]
        c.pool.shutdown()

    asyncio.run(run())


def test_no_retries_after_access_denied(tmp_path):
    async def run():
        c = managed(tmp_path)
        c._get_once = AsyncMock(side_effect=MobisBlockedError())
        with pytest.raises(MobisUnavailableError):
            await c.get_prices("877112K000", "KIA")
        assert c._get_once.await_count == 1
        c.pool.shutdown()

    asyncio.run(run())


def test_pause_repeat_alert_restart_and_recovery(tmp_path):
    async def run():
        c = managed(tmp_path)
        pool = c.pool
        s = pool.states[0]
        for _ in range(2):
            await pool.release(s, 0.2, MobisClientError("error"))
        await pool.release(s, 0.2, None)
        assert pool.rows[0]["failures"] == 0
        for n in range(3):
            s.busy = True
            await pool.release(s, 0.2, MobisClientError("error"))
            if n < 2:
                assert not s.disabled
        assert s.disabled == "three_failures"
        assert 1795 < pool.rows[0]["retry_at"] - time.time() <= 1800
        async with pool.bind("877112K001") as route:
            assert (await pool.acquire(route)).index == 1
            await pool.release(route.state, 0.1, None)
        c._get_once = AsyncMock(side_effect=MobisClientError("error"))
        await pool.check(1, 2)
        assert pool.snapshot()["pending"] == 1
        pool.shutdown()
        c = managed(tmp_path)
        pool = c.pool
        assert pool.states[0].disabled == "three_failures"
        alert = pool.lease()
        assert alert["reason"] == "three_failures"
        assert alert["proxy"] == 1 and pool.lease() is None
        assert "writeonly" not in repr(alert)
        pool.acknowledge(alert["id"])
        c._get_once = AsyncMock(return_value=EMPTY)
        await pool.check(1, 2)
        assert not pool.states[0].disabled and not pool.rows[0]["failures"]
        assert not pool.snapshot()["pending"]
        await pool.change("disable", 1, dict(revision=3))
        await pool.check(1, 4)
        assert pool.states[0].disabled == "manual"
        assert pool.rows[0]["retry_at"] is None and pool.snapshot()["pending"] == 1
        pool.shutdown()

    asyncio.run(run())


def test_upgrade_enforces_new_limit_once_and_preserves_old_disables(tmp_path):
    pool = managed(tmp_path).pool
    with pool.db:
        for i, failures in enumerate((2, 3, 4, 5, 3)):
            pool.rows[i]["failures"] = failures
            if i == 3:
                pool.disable(pool.states[i], "five_failures")
            elif i == 4:
                pool.disable(pool.states[i], "manual")
            pool.save(pool.states[i])
    old_retry = pool.rows[3]["retry_at"]
    pool.shutdown()

    for _ in range(2):
        pool = managed(tmp_path).pool
        try:
            assert [s.disabled for s in pool.states[:5]] == [
                "", "three_failures", "three_failures", "five_failures", "manual"
            ]
            assert pool.rows[0]["failures"] == 2
            assert all(pool.rows[i]["revision"] == 2 for i in (1, 2))
            assert all(pool.rows[i]["retry_at"] for i in (1, 2))
            assert pool.rows[3]["retry_at"] == old_retry
            assert pool.rows[4]["retry_at"] is None
            assert pool.snapshot()["pending"] == 4
        finally:
            pool.shutdown()


def test_slow_outcomes_and_interrupted_requests(tmp_path):
    async def run():
        c = managed(tmp_path)
        p = c.pool
        s = p.states[2]
        for seconds in (6, 0.4, 6.5, 0.4):
            await p.release(s, seconds, None)
        await p.release(s, 7, asyncio.CancelledError())
        assert not s.disabled
        await p.release(s, 6, None)
        assert s.disabled == "slow"
        assert p.snapshot()["proxies"][2]["interrupted"] == 1
        c._get_once = AsyncMock(return_value=EMPTY)
        await p.check(3, 2)
        assert not s.disabled
        p.shutdown()

    asyncio.run(run())


def test_proxy_management_and_masking(tmp_path):
    async def run():
        c = managed(tmp_path)
        p = c.pool
        d = dict(
            name="changed",
            endpoint="socks5h://proxy.example:8001",
            username="user",
            revision=1,
        )
        await p.change("edit", 1, d)
        assert "writeonly" not in json.dumps(p.snapshot())
        assert "writeonly" in p.states[0].proxy
        with pytest.raises(Conflict):
            await p.change("disable", 1, dict(revision=1))
        with pytest.raises(Conflict):
            await p.change(
                "edit", 1, dict(d, revision=2, endpoint="proxy.example:8002")
            )
        with pytest.raises(ValueError):
            await p.change("edit", 1, dict(d, revision=2, endpoint="127.0.0.1:8002"))
        with pytest.raises(ValueError):
            await dispatch(p, {"op": "list"}, True)
        await p.change("delete", 1, dict(revision=2))
        assert len(p.snapshot()["proxies"]) == 19
        await p.change("add", None, {**d, "password": "new-pass"})
        assert len(p.snapshot()["proxies"]) == 20 and "new-pass" not in str(
            p.snapshot()
        )
        for r in p.rows:
            await p.change("disable", r["id"], dict(revision=r["revision"]))
        with pytest.raises(MobisUnavailableError):
            async with p.bind("877112K001"):
                pytest.fail("disabled proxies must not be assigned")
        p.shutdown()

    asyncio.run(run())


def test_request_spacing_including_warmup_and_other_methods(tmp_path):
    async def run():
        # Isolate per-proxy spacing so the global dispatcher cannot mask a missing wait.
        c = managed(tmp_path, global_interval_seconds=0)
        t = []

        async def fake(request):
            t.append(time.monotonic())
            return httpx.Response(200, text=EMPTY)

        s = c.pool.states[0]
        client = c._make_http_client(s.proxy)
        hooks = client.event_hooks
        await client.aclose()
        s.client = httpx.AsyncClient(
            base_url="https://example.com",
            event_hooks=hooks,
            transport=httpx.MockTransport(fake),
        )
        for _ in range(2):
            await c._get_once("/search", {}, "/home", s.proxy)
        assert c.settings.proxy_min_interval_seconds == 1
        assert len(t) == 3 and min(t[i + 1] - t[i] for i in range(2)) >= 0.99
        await c.aclose()
        c.pool.shutdown()

    asyncio.run(run())


def test_private_channels(tmp_path):
    async def run():
        c = MobisClient(settings())
        for folder in ("admin", "stock"):
            (tmp_path / folder).mkdir()
        c._get_once = AsyncMock(return_value=NO_STORE)
        async with control(c, tmp_path):
            for folder, op, status in [
                ("admin", "list", 200),
                ("stock", "list", 422),
                ("stock", "stock", 200),
            ]:
                reader, writer = await asyncio.open_unix_connection(
                    str(tmp_path / folder / "pool.sock")
                )
                writer.write(
                    json.dumps(dict(op=op, part_number="877112K000")).encode() + b"\n"
                )
                info = json.loads(await reader.readline())
                assert info["status"] == status
                assert "writeonly" not in str(info)
                if op == "stock":
                    assert info["data"]["kia"] == info["data"]["hyundai"] == 0
                writer.close()
                await writer.wait_closed()

    asyncio.run(run())


def test_relay_credentials_and_wire_format(tmp_path, monkeypatch):
    (tmp_path / "admin").mkdir()
    (tmp_path / "stock").mkdir()
    secret = "f" * 64
    (tmp_path / "relay.sha256").write_text(hashlib.sha256(secret.encode()).hexdigest())
    monkeypatch.setattr(main, "settings", settings())
    monkeypatch.setenv("MOBIS_POOL_DIR", str(tmp_path))
    path = "/api/v1/parts/877112K000/price"
    with TestClient(main.app) as client:
        assert client.get(path, auth=("mobis-relay", "bad")).status_code == 401
        main.app.state.mobis_client._get_once = AsyncMock(return_value=EMPTY)
        assert client.get(path, auth=("mobis-relay", secret)).status_code == 200
    (tmp_path / "relay.key").write_text(secret)
    monkeypatch.setenv("MOBIS_RELAY_TOKEN_FILE", str(tmp_path / "relay.key"))
    monkeypatch.setenv("MOBIS_RELAY_URL", "https://erp.example/api/mobis/v1")
    with TestClient(relay.app) as client:
        assert client.get(path).status_code == 401
        mock = AsyncMock(
            return_value=httpx.Response(
                200,
                request=httpx.Request("GET", "https://example.com"),
                json=dict(
                    part_number="877112K000",
                    korean_name=None,
                    english_name=None,
                    price_HYUNDAI="50",
                    price_KIA=None,
                    sale_usd_KIA=None,
                ),
            )
        )
        relay.app.state.upstream.get = mock
        resp = client.get(
            path, auth=(relay.settings.auth_username, relay.settings.auth_password)
        )
        assert resp.status_code == 200 and "sale_usd_KIA" not in resp.json()
        assert mock.await_count == 1
