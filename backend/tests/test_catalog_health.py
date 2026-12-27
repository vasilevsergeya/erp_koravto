import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select

from app.api.integration_health import health
from app.core.db import SessionLocal
from app.models import Notification, User
from app.services import catalog_health as monitor
from app.services import supplier_facts as facts


def test_source_refusal_is_bounded():
    response = httpx.Response(
        503,
        request=httpx.Request("GET", "https://example.invalid/"),
        json={"detail": "Mobis collection failed (MobisBlockedError)"},
    )
    read = AsyncMock(
        side_effect=httpx.HTTPStatusError("", request=response.request, response=response)
    )
    result = asyncio.run(facts.checked(read, "X1"))
    assert result == {"state": "error", "error_code": "mobis_blocked"}
    assert read.await_count == 1


def test_batch_preserves_completed_rows(monkeypatch):
    async def lookup(client, number, formula, *, cache):
        if number == "X2":
            await asyncio.sleep(10)
        return {"number": number, "mobis": {"price": {"state": "ok", "usd": "12.00"}}}

    monkeypatch.setattr(monitor, "report", AsyncMock())
    monkeypatch.setattr(facts, "assistant_parts_client", AsyncMock)
    monkeypatch.setattr(facts, "fetch_part", lookup)
    monkeypatch.setattr(facts, "LOOKUP_SECONDS", 0.1)
    first, second = asyncio.run(facts.fetch_parts(["X1", "X2"], None))
    assert first["mobis"]["price"]["usd"] == "12.00"
    assert monitor.failure(second) == "batch_timeout"


def test_read_probe_does_not_hide_supplier_outage():
    state = monitor.update({}, None, "t0")
    for i in range(5):
        state = monitor.update(state, "price_mobis_blocked", str(i))
        assert bool(state.get("warning")) == (i == 4)
    state = monitor.update(state, None, "t6", probe=True)
    assert state["warning"] and state["last_success_at"] == "t0"
    state = monitor.update(state, None, "t7")
    assert "warning" not in state and state["last_error_at"] == "4"


@pytest.mark.skipif(os.getenv("CRM_INTEGRATION_TEST") != "1", reason="isolated PostgreSQL")
def test_156_one_alert_per_incident(monkeypatch):
    from tests.isolated_database import isolated_database

    with isolated_database():
        with SessionLocal.begin() as db:
            db.add(User(id="duty", role="manager", email="duty@example.invalid", password_hash=""))
        monkeypatch.setattr(monitor, "settings", lambda db: SimpleNamespace(duty_user_id="duty"))
        monitor.record(["catalog_unavailable"], probe=True)
        monitor.record(["catalog_unavailable"] * 6)
        with SessionLocal() as db:
            result = health(SimpleNamespace(role="admin"), db)
            assert result["catalog"]["last_error_code"] == "catalog_unavailable"
            assert result["warnings"][0]["code"] == "catalog"
            assert list(db.scalars(select(Notification.user_id))) == ["duty"]
        monitor.record([None] + ["price_mobis_blocked"] * 7)
        with SessionLocal() as db:
            assert list(db.scalars(select(Notification.user_id))) == ["duty", "duty"]


def test_172_terminal_details_match_mobis_service():
    import ast
    from pathlib import Path

    from app.services.catalog_quotes import MOBIS_TERMINAL_ERRORS

    source = Path(__file__).resolve().parents[2] / "integrations/parts/mobis/mobis_api/client.py"
    if not source.exists():
        pytest.skip("Contract check requires the full repository")
    # The deadline is transient, as are the formatted collection failures.
    refusals = {
        node.exc.args[0].value
        for node in ast.walk(ast.parse(source.read_text()))
        if isinstance(node, ast.Raise)
        and isinstance(node.exc, ast.Call)
        and getattr(node.exc.func, "id", None) == "MobisUnavailableError"
        and isinstance(node.exc.args[0], ast.Constant)
    }
    assert refusals == MOBIS_TERMINAL_ERRORS.keys() | {
        "Mobis request deadline exceeded; availability is unknown"
    }


@pytest.mark.parametrize("source", ["price", "stores"])
@pytest.mark.parametrize("detail,code", [
    ("Mobis access restricted", "mobis_blocked"),
    ("No available proxies", "mobis_no_proxies"),
    ("Assigned proxy unavailable", "mobis_proxy_unavailable"),
    ("Five failed attempts for this lookup", "mobis_attempts_exhausted"),
    ("Mobis request deadline exceeded; availability is unknown", "http_503"),
    ("Mobis collection failed after 5 attempt(s) (TimeoutError); availability is unknown", "http_503"),
])
def test_172_mobis_503_retries_and_health(monkeypatch, source, detail, code):
    from app.services.catalog_quotes import SUPPLIER_ATTEMPTS

    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    request = httpx.Request("GET", "https://example.invalid/")
    response = httpx.Response(503, request=request, json={"detail": detail})
    read = AsyncMock(side_effect=httpx.HTTPStatusError("", request=request, response=response))
    result = asyncio.run(facts.checked(read, "X1"))
    assert read.await_count == (SUPPLIER_ATTEMPTS if code == "http_503" else 1)
    assert result == {"state": "error", "error_code": code}
    failure = monitor.failure({"mobis": {source: result}})
    state = monitor.update({}, failure, "t0")
    assert state["last_error_code"] == source + "_" + code
    if code == "mobis_proxy_unavailable":
        assert state["last_error_label"] == "Назначенный прокси MOBIS недоступен"
        assert "last_error_label" not in monitor.update(state, "catalog_unavailable", "t1")
