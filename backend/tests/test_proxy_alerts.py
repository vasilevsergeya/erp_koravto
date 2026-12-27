from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api import auth, proxies


@pytest.mark.parametrize(
    "reason,description,automatic",
    [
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
    body = send.call_args.args[3]
    assert description in body
    assert ("Повторная проверка через 30 минут" in body) == automatic
    assert ("Автовозврат отключён" in body) != automatic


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
