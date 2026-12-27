"""Administrator actions on individual proxies, with no external requests."""

import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from test_dispatcher import PRICE, managed

from mobis_api.control import dispatch
from mobis_api.parser import MobisBlockedError
from mobis_api.registry import Conflict


@pytest.mark.parametrize("reason", ["", "manual", "blocked"])
def test_reset_only_selected_counters_survives_restart(tmp_path, reason):
    async def run():
        client = managed(tmp_path)
        pool = client.pool
        try:
            target = pool.states[1]
            for state in pool.states[:2]:
                for error in (None, asyncio.CancelledError(), TimeoutError()):
                    pool.start(state)
                    await pool.release(state, 0.2, error)
            target.failures = 1
            client._get_once = AsyncMock(return_value=PRICE.format("58310G7A30"))
            if reason == "blocked":
                client._get_once.side_effect = MobisBlockedError()
            await pool.check(2, 1, manual=True)
            if reason == "manual":
                await pool.change("disable", 2, {"revision": 1})
            client.dispatcher.pause("rate", 600)
            deadlines = target.available_at, target.denied_until
            before = pool.snapshot()
            expected = deepcopy(pool.rows)
            revision = expected[1]["revision"]
            expected[1].update(
                revision=revision + 1,
                total=0,
                ok=0,
                failed=0,
                interrupted=0,
                failures=0,
                times=[],
                starts=[],
                window=[],
            )
            result = await dispatch(
                pool, {"op": "reset-counters", "id": 2, "revision": revision}, False
            )
            assert pool.rows == expected
            assert target.failures == 0 and target.disabled == reason
            assert (target.available_at, target.denied_until) == deadlines
            assert result["proxies"][1] == {
                **before["proxies"][1],
                "revision": revision + 1,
                "total": 0,
                "ok": 0,
                "failed": 0,
                "interrupted": 0,
                "failures": 0,
                "samples": 0,
                "average_ms": None,
                "per_minute": 0,
            }
            assert client._get_once.await_count == 1
            pool.shutdown()
            pool = managed(tmp_path).pool
            assert pool.rows == expected
            assert pool.states[1].disabled == reason
            assert pool.snapshot()["pending"] == before["pending"]
            assert pool.snapshot()["dispatcher"] == before["dispatcher"]
        finally:
            pool.shutdown()

    asyncio.run(run())


def test_reset_rejects_stale_busy_or_non_admin_requests(tmp_path):
    async def run():
        pool = managed(tmp_path).pool
        try:
            await pool.release(pool.states[0], 0.1, None)
            before = deepcopy(pool.rows)
            command = {"op": "reset-counters", "id": 1, "revision": 1}
            with pytest.raises(ValueError):
                await dispatch(pool, command, True)
            with pytest.raises(Conflict):
                await dispatch(pool, dict(command, revision=2), False)
            pool.states[0].busy = True
            with pytest.raises(Conflict):
                await dispatch(pool, command, False)
            assert pool.rows == before and pool.states[0].busy
        finally:
            pool.shutdown()

    asyncio.run(run())


def test_manual_checks_can_overlap_only_on_distinct_proxies(tmp_path):
    async def run():
        client = managed(tmp_path)
        pool = client.pool
        started = asyncio.Event()
        finish = asyncio.Event()

        async def probe(path, params, referer, proxy):
            if proxy == pool.states[0].proxy:
                started.set()
                await finish.wait()
                raise TimeoutError()
            assert proxy == pool.states[1].proxy
            return PRICE.format("58310G7A30")

        client._get_once = AsyncMock(side_effect=probe)
        first = asyncio.create_task(pool.check(1, 1, manual=True))
        try:
            async with asyncio.timeout(2):
                await started.wait()
                with pytest.raises(Conflict):
                    await pool.check(1, 1, manual=True)
                assert await pool.check(2, 1, manual=True) == "ok"
                assert pool.states[0].busy and not pool.states[1].busy
                finish.set()
                assert await first == "timeout"
            assert client._get_once.await_count == 2
            assert [(r["ok"], r["failed"]) for r in pool.rows[:2]] == [(0, 1), (1, 0)]
            assert not any(state.busy for state in pool.states)
        finally:
            finish.set()
            await asyncio.gather(first, return_exceptions=True)
            pool.shutdown()

    asyncio.run(run())
