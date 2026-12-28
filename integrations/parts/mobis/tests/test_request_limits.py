"""Offline concurrency, HTTP pacing and admin socket checks, no live supplier."""
import asyncio
import json
import sqlite3
import time
from dataclasses import replace

import httpx
import pytest

from mobis_api import main
from mobis_api.client import MobisClient
from mobis_api.control import control, dispatch
from mobis_api.dispatcher import Dispatcher, Limits, source
from mobis_api.registry import Conflict, Registry


DEFAULT = dict(revision=1, max_concurrent=2, global_interval_seconds=1, proxy_interval_seconds=1)
EDIT = dict(revision=1, max_concurrent=3, global_interval_seconds=.25, proxy_interval_seconds=1.25)


def client():
    return MobisClient(replace(
        main.settings, proxies=tuple(f"http://proxy{i}.invalid:8080" for i in range(20)),
        mobis_base_url="https://catalog.invalid",
    ))


async def socket_call(path, area, op, **args):
    reader, writer = await asyncio.open_unix_connection(str(path / area / "pool.sock"))
    try:
        writer.write(json.dumps(dict(op=op, **args)).encode() + b"\n")
        await writer.drain()
        return json.loads(await reader.readline())
    finally:
        writer.close()
        await writer.wait_closed()


def test_admin_only_validation_conflict_and_restart(tmp_path):
    async def run():
        for area in ("admin", "stock"):
            (tmp_path / area).mkdir()
        c = client()
        async with control(c, tmp_path):
            p = c.pool
            assert p.snapshot()["limits"] == DEFAULT
            await p.change("disable", 1, dict(revision=1))
            c.dispatcher.pause("rate", 600)
            deadline = c.dispatcher.retry_at
            assert (await socket_call(tmp_path, "stock", "limits", **EDIT))["status"] == 422
            for change in (
                dict(revision=True), dict(max_concurrent=2.0), dict(max_concurrent=21),
                dict(max_concurrent=False), dict(max_concurrent=0), dict(global_interval_seconds=0),
                dict(global_interval_seconds=.251), dict(global_interval_seconds="1"),
                dict(proxy_interval_seconds=.9), dict(proxy_interval_seconds=10.1),
                dict(proxy_interval_seconds=float("nan")), dict(extra=True),
            ):
                assert (await socket_call(tmp_path, "admin", "limits", **(EDIT | change)))["status"] == 422
            assert p.snapshot()["limits"] == DEFAULT
            saved = dict(EDIT, revision=2)
            replies = await asyncio.gather(*(socket_call(tmp_path, "admin", "limits", **EDIT)
                                             for _ in range(2)))
            assert sorted(x["status"] for x in replies) == [200, 409]
            assert next(x["data"] for x in replies if x["status"] == 200) == saved
            assert p.snapshot()["limits"] == saved
            assert p.snapshot()["dispatcher"]["interval"] == .25
            assert (await dispatch(p, {"op": "status"}, True))["min_interval_seconds"] == 1.25
            assert c.dispatcher.paused and c.dispatcher.retry_at == deadline
            assert p.states[0].disabled == "manual"
            with pytest.raises(Conflict):
                await p.set_limits(EDIT)
            p.db.execute("PRAGMA query_only=ON")
            with pytest.raises(sqlite3.OperationalError):
                await p.set_limits(dict(saved, max_concurrent=1))
            assert p.snapshot()["limits"] == saved
        fresh = client()
        async with control(fresh, tmp_path):
            assert fresh.pool.snapshot()["limits"] == saved
            assert fresh.dispatcher.paused and fresh.dispatcher.retry_at == deadline
            assert fresh.pool.states[0].disabled == "manual"
            assert fresh.dispatcher.snapshot(fresh.cache)["active"] == 0
    asyncio.run(run())


def test_changes_wake_waiters_and_drain_active_without_cancelling(tmp_path):
    async def run():
        c = client()
        p = c.pool = Registry(c, tmp_path / "pool.db")
        gate = c.dispatcher
        async def enter(kind, index):
            source.set(kind)
            await gate.enter(index)
            return time.monotonic()
        try:
            await p.set_limits(dict(EDIT, global_interval_seconds=10, max_concurrent=1))
            await gate.enter(1)
            start = time.monotonic()
            b = asyncio.create_task(enter("bulk", 2))
            a = asyncio.create_task(enter("ai", 3))
            await asyncio.sleep(.01)
            assert not b.done() and not a.done()
            await p.set_limits(dict(EDIT, revision=2))
            t2, t3 = await asyncio.wait_for(asyncio.gather(a, b), 2)
            assert min(t2-start, t3-t2) >= .24 and len(gate._active) == 3
            await p.set_limits(dict(EDIT, revision=3, max_concurrent=1))
            next_task = asyncio.create_task(enter("service", 4))
            gate.leave(2)
            gate.leave(3)
            await asyncio.sleep(.3)
            assert not next_task.done() and gate._active == {1}
            gate.leave(1)
            await asyncio.wait_for(next_task, 1)
            gate.leave(4)
            assert not gate._active and not gate._waiting
        finally:
            p.shutdown()
    asyncio.run(run())


def test_raised_delay_rechecked_before_start_and_no_head_of_line_blocking():
    async def run():
        gate = Dispatcher(.1, 0)
        await gate.enter(1)
        gate.leave(1)
        now = time.monotonic()
        slow = asyncio.create_task(gate.enter(2, previous=now))
        await asyncio.sleep(.01)
        gate.configure(Limits(2, 1, .25, 4))
        await asyncio.wait_for(gate.enter(3), 1)
        assert time.monotonic()-now >= .24 and not slow.done()
        gate.leave(3)
        gate.configure(Limits(3, 1, .25, 1))
        await asyncio.wait_for(slow, 1.5)
        assert time.monotonic()-now >= .99
        gate.leave(2)
    asyncio.run(run())


def test_live_pacing_applies_to_redirect_warmup_and_checks(tmp_path):
    async def run():
        c = client()
        p = c.pool = Registry(c, tmp_path / "pool.db")
        starts = []
        async def handle(req):
            starts.append(time.monotonic())
            if len(starts) == 1:
                return httpx.Response(302, headers={"location": "/landing"})
            number = req.url.params.get("inText")
            if number:
                return httpx.Response(200, text=(
                    f"<table><tr><td>{number}</td><td>Test</td><td>1234</td></tr></table>"
                ))
            return httpx.Response(200, text="<html></html>")
        s = p.states[0]
        original = c._make_http_client(s.proxy)
        await original.aclose()
        s.client = httpx.AsyncClient(
            base_url="https://catalog.invalid", follow_redirects=True,
            event_hooks=original.event_hooks, transport=httpx.MockTransport(handle),
        )
        try:
            await p.set_limits(EDIT)
            assert await p.check(1, 1, manual=True) == "ok"
            assert p.rows[0]["check_ms"] < 1000
            assert await p.check(1, 1) == "ok"
            assert len(starts) == 4
            assert all(b-a >= 1.24 for a, b in zip(starts, starts[1:]))
            assert sum(p.rows[0]["times"]) < 1500
        finally:
            await c.aclose()
            p.shutdown()
    asyncio.run(run())
