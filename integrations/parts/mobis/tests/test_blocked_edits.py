"""Offline regression tests for admin edits to a denied endpoint."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from mobis_api.control import dispatch
from mobis_api.parser import MobisBlockedError
from mobis_api.registry import Conflict
from test_dispatcher import EMPTY, PRICE, managed


async def admin(pool, op, slot, **data):
    revision = pool.rows[slot - 1]["revision"]
    return await dispatch(pool, dict(op=op, id=slot, revision=revision, **data), False)


async def deny(pool, slot):
    pool.client._get_once = AsyncMock(side_effect=MobisBlockedError())
    await admin(pool, "check", slot)
    assert pool.rows[slot - 1]["blocked"] and not pool.client.dispatcher.paused


@pytest.mark.parametrize("operation", ["edit", "delete_and_add"])
def test_endpoint_requires_reference_price_after_admin_change(tmp_path, operation):
    async def run():
        pool = managed(tmp_path).pool
        try:
            await deny(pool, 2)
            data = dict(endpoint="socks5h://p1.invalid:8000", username="test", name="renamed")
            if operation == "edit":
                slot = 2
                await admin(pool, "edit", slot, **data)
            else:
                await admin(pool, "delete", 2)
                await admin(pool, "delete", 1)  # Re-add in a different slot after restart.
                pool.shutdown()
                pool = managed(tmp_path).pool
                slot = 1
                await admin(pool, "add", slot, **data)

            state = pool.states[slot - 1]
            state.denied_until = 0  # Simulate the end of the brief per-slot cooldown.
            probe = pool.client._get_once = AsyncMock(side_effect=[EMPTY, PRICE.format("58310G7A30")])
            for _ in range(2):
                assert state.disabled == "blocked"
                with pytest.raises(Conflict):
                    await admin(pool, "enable", slot)
                await admin(pool, "check", slot)
            assert [call.args[1]["inText"] for call in probe.await_args_list] == ["58310G7A30"] * 2
            assert not state.disabled and not pool.rows[slot - 1]["blocked"]
            assert not pool.client.dispatcher.paused
        finally:
            pool.shutdown()

    asyncio.run(run())


def test_manual_disable_while_probe_in_flight_wins(tmp_path):
    async def run():
        pool = managed(tmp_path).pool
        try:
            await deny(pool, 1)
            state = pool.states[0]
            state.denied_until = 0

            async def during_probe(path, params, *args):
                assert state.busy and params["inText"] == "58310G7A30"
                await admin(pool, "disable", 1)
                return PRICE.format("58310G7A30")

            pool.client._get_once = during_probe
            await admin(pool, "check", 1)
            assert state.disabled == "manual" and pool.rows[0]["blocked"]
            with pytest.raises(Conflict):
                await admin(pool, "enable", 1)
            pool.client._get_once = AsyncMock(return_value=PRICE.format("58310G7A30"))
            await admin(pool, "check", 1)
            assert not pool.rows[0]["blocked"] and pool.rows[0]["retry_at"] is None
            assert state.disabled == "manual" and not pool.client.dispatcher.paused
        finally:
            pool.shutdown()

    asyncio.run(run())
