from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api import auth, proxies


@pytest.mark.parametrize(
    "reason,description,automatic",
    [
        ("blocked", "MOBIS заблокировал доступ с этого адреса", True),
        ("three_failures", "3 ошибки подряд", True),
        ("five_failures", "5 ошибок подряд", True),
        ("slow", "3 ответа от 6 секунд", True),
        ("manual", "выключен администратором", False),
    ],
)
def test_proxy_alert_describes_reason_and_recovery(monkeypatch, reason, description, automatic):
    send = Mock()
    monkeypatch.setattr(proxies, "smtp_send", send)
    monkeypatch.setattr(proxies, "SessionLocal", MagicMock())
    monkeypatch.setattr(
        proxies, "smtp_settings", lambda db: {"host": "example.invalid", "from_email": "a@example.invalid"}
    )
    proxies.deliver(
        dict(proxy=1, endpoint="proxy.example", reason=reason, created=1700000000, id=1),
        "alerts@example.invalid",
    )
    send.assert_called_once()
    title, body = send.call_args.args[2:]
    assert "прокси №1 исключён из ротации" in title
    assert description in body
    assert ("через 30 минут" in body) == automatic
    assert ("Автовозврат отключён" in body) != automatic
    if reason == "blocked":
        assert "до подтверждения цены контрольного артикула 58310G7A30" in body
        assert "при ручной или автоматической проверке" in body
        assert "автоматически проверит прокси через 30 минут, если MOBIS доступен" in body
        assert "При общей паузе" in body
        assert send.call_args.kwargs["delivery_id"] == "mobis-proxy-1-1700000000"


@pytest.mark.parametrize("reason", ["blocked", "rate", "mass_errors", "maintenance"])
def test_source_alert_describes_common_pause(monkeypatch, reason):
    send = Mock()
    monkeypatch.setattr(proxies, "smtp_send", send)
    monkeypatch.setattr(proxies, "SessionLocal", MagicMock())
    monkeypatch.setattr(
        proxies, "smtp_settings", lambda db: {"host": "example.invalid", "from_email": "a@example.invalid"}
    )
    proxies.deliver(
        dict(proxy=0, endpoint="MOBIS", reason="source_" + reason, created=1700000000, id=2),
        "alerts@example.invalid",
    )
    title, body = send.call_args.args[2:]
    assert "приостановлены" in title and "№0" not in title + body
    expected = "восстановления доступа" if reason == "blocked" else "следующей попытки"
    assert expected in body
    assert "/administration/proxies" in body
    assert "58310G7A30" not in body


@pytest.fixture
def proxy_api():
    app = FastAPI()
    app.include_router(proxies.router)
    user = SimpleNamespace(role="admin")
    app.dependency_overrides[auth.current_user] = lambda: user
    with TestClient(app) as client:
        yield client, user


def test_proxy_progress_is_admin_only_and_excludes_customer_data(monkeypatch, proxy_api):
    client, user = proxy_api
    pool = AsyncMock(return_value={"dispatcher": {"active": 1}})
    monkeypatch.setattr(proxies, "call_pool", pool)
    draft = dict(
        draft_id="draft", conversation_id="dialog", number="C-00001", total=150, completed=87,
        pending=63, state="paused", updated_at=1700000000, resume_at=None,
    )
    progress = Mock(return_value=[dict(draft, phone="hidden", text="hidden", facts=["hidden"])])
    monkeypatch.setattr(proxies.assistant_mobis, "draft_progress", progress)
    user.role = "manager"
    assert client.get("/api/admin/proxies").status_code == 403
    pool.assert_not_awaited()
    progress.assert_not_called()
    user.role = "admin"
    assert client.get("/api/admin/proxies").json() == {
        "dispatcher": {"active": 1}, "drafts": [draft],
    }
    progress.side_effect = TimeoutError()
    assert client.get("/api/admin/proxies").json() == {
        "dispatcher": {"active": 1}, "drafts": None,
    }


def test_reset_proxy_counters_requires_admin_and_revision(monkeypatch, proxy_api):
    client, user = proxy_api
    pool = AsyncMock(return_value={"proxies": []})
    monkeypatch.setattr(proxies, "call_pool", pool)
    path = "/api/admin/proxies/7/reset-counters"
    user.role = "manager"
    assert client.post(path, json={"revision": 3}).status_code == 403
    user.role = "admin"
    for bad in [{}, {"revision": 0}, {"revision": True}]:
        assert client.post(path, json=bad).status_code == 422
    pool.assert_not_awaited()
    assert client.post(path, json={"revision": 3}).json() == {"proxies": []}
    pool.assert_awaited_once_with("reset-counters", id=7, revision=3)
    pool.side_effect = HTTPException(409, "Прокси занят.")
    assert client.post(path, json={"revision": 3}).status_code == 409


def test_request_limits_require_admin_and_current_revision(monkeypatch, proxy_api):
    client, user = proxy_api
    path = "/api/admin/proxies/limits"
    body = dict(revision=1, max_concurrent=3, global_interval_seconds=1.25, proxy_interval_seconds=4)
    updated = dict(body, revision=2)
    pool = AsyncMock(return_value=updated)
    monkeypatch.setattr(proxies, "call_pool", pool)
    user.role = "manager"
    assert client.put(path, json=body).status_code == 403
    pool.assert_not_awaited()
    user.role = "admin"
    response = client.put(path, json=body)
    assert response.status_code == 200 and response.json() == updated
    pool.assert_awaited_once_with("limits", **body)
    pool.side_effect = HTTPException(409, "Настройки изменились.")
    assert client.put(path, json=body).status_code == 409


def test_request_limits_reject_invalid_settings_before_pool(monkeypatch, proxy_api):
    client, _ = proxy_api
    path = "/api/admin/proxies/limits"
    body = dict(revision=1, max_concurrent=1, global_interval_seconds=0.25, proxy_interval_seconds=1)
    pool = AsyncMock(return_value=dict(body, revision=2))
    monkeypatch.setattr(proxies, "call_pool", pool)
    for bad in [
        {}, dict(body, revision=0), dict(body, revision=True), dict(body, force=True),
        dict(body, max_concurrent=0), dict(body, max_concurrent=21), dict(body, max_concurrent=1.5),
        dict(body, max_concurrent=True), dict(body, global_interval_seconds=0.24),
        dict(body, global_interval_seconds=10.01), dict(body, global_interval_seconds="1"),
        dict(body, global_interval_seconds=0.251), dict(body, global_interval_seconds=1.00000000001),
        dict(body, proxy_interval_seconds=0.99), dict(body, proxy_interval_seconds=10.01),
        dict(body, proxy_interval_seconds=True), dict(body, proxy_interval_seconds=1.001),
    ]:
        assert client.put(path, json=bad).status_code == 422, bad
    for invalid in [float("inf"), float("nan")]:
        with pytest.raises(ValidationError):
            proxies.RequestLimits.model_validate(dict(body, global_interval_seconds=invalid))
    pool.assert_not_awaited()
    assert client.put(path, json=body).status_code == 200
    upper = dict(revision=2, max_concurrent=20, global_interval_seconds=10, proxy_interval_seconds=10)
    pool.return_value = dict(upper, revision=3)
    assert client.put(path, json=upper).json() == pool.return_value


def test_source_resume_needs_admin_and_confirmed_timestamp(monkeypatch, proxy_api):
    client, user = proxy_api
    pool = AsyncMock(return_value={})
    monkeypatch.setattr(proxies, "call_pool", pool)
    path = "/api/admin/proxies/resume"
    body = {"paused_at": 1700000000.25, "confirmed": True}
    user.role = "manager"
    assert client.post(path, json=body).status_code == 403
    user.role = "admin"
    for bad in [{}, dict(body, confirmed=False), dict(body, confirmed=1), dict(body, force=True)]:
        assert client.post(path, json=bad).status_code == 422
    pool.assert_not_awaited()
    assert client.post(path, json=body).status_code == 200
    pool.assert_awaited_once_with("resume", **body)
    pool.side_effect = HTTPException(409, "Состояние изменилось")
    assert client.post(path, json=body).status_code == 409


def test_mobis_history_admin_filters_and_no_private_fields(monkeypatch, proxy_api):
    client, user = proxy_api
    item = dict(
        id=700, request_id="abcdef1234567890", started_at=1700000000.1, finished_at=1700000000.4,
        duration_ms=300, source="bulk", part_number="AB123456", brand="KIA", operation="availability",
        page=1, attempt=1, proxy_id=7, phase="request", http_status=200, result="blocked",
        reason="black_y",
    )
    pool = AsyncMock(return_value={
        "items": [dict(item, endpoint="private", username="private", body="private")],
        "next_before": 700, "dropped": 0, "proxies": ["private"],
    })
    monkeypatch.setattr(proxies, "call_pool", pool)
    path = "/api/admin/proxies/history"
    user.role = "manager"
    assert client.get(path).status_code == 403
    pool.assert_not_awaited()
    user.role = "admin"
    for bad in [
        dict(proxy_id=21), dict(proxy_id=0), dict(limit=101), dict(limit=0), dict(before=-1),
        dict(before=2**64), dict(source="unrecognized"), dict(result="invalid"), dict(phase="x"),
        dict(part_number="---"), dict(part_number="%'"), dict(since=10, until=8), dict(since="nan"),
        dict(until="inf"), dict(request_id="x"), dict(op="delete"),
    ]:
        assert client.get(path, params=bad).status_code == 422, bad
    pool.assert_not_awaited()
    params = dict(
        before=800, limit=1, source="bulk", part_number="ab-123 4", proxy_id=7,
        operation="availability", result="error", phase="request", since=1699900000.0,
        until=1700100000.0, request_id="abcdef1234567890",
    )
    reply = client.get(path, params=params)
    assert reply.status_code == 200
    assert "no-store" in reply.headers["Cache-Control"]
    assert reply.json() == {"items": [item], "next_before": 700, "dropped": 0}
    pool.assert_awaited_once_with("history", **dict(params, part_number="AB1234"))
    pool.reset_mock()
    assert client.get(path).status_code == 200
    pool.assert_awaited_once_with("history", limit=50)
    pool.reset_mock()
    assert client.get(path, params={"phase": "http"}).status_code == 200
    pool.assert_awaited_once_with("history", limit=50, phase="http")
    pool.side_effect = HTTPException(503, "Сервис прокси не отвечает.")
    assert client.get(path).status_code == 503
