"""Order supplements with an in-memory preview cache and a synthetic 1C service."""

import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import order_supplements as service
from app.api.auth import current_user
from app.core.db import get_db

ORDER, REASON = str(uuid4()), str(uuid4())
URL = f"/api/onec-orders/{ORDER}/supplement"
DRAFT = dict(version="v1", reason_id=REASON, amount="12,3", purpose="Delivery", note="Quote")


@pytest.fixture
def api(monkeypatch):
    reason = dict(id=REASON, name="Доставка", template="{Клиент}, {Заказ}: {СуммаДоплаты} USD")
    state = dict(
        id=ORDER,
        number="INV-1",
        version="v1",
        client="Test",
        channel="#42",
        email="a@example.test",
        reasons=[reason],
        can_write=True,
        reason_id=None,
        reason="",
        purpose="",
        amount=0,
        note="",
        invoice_id="",
        status="",
        sent=False,
        letter_sent=False,
    )
    result = dict(id=ORDER, invoice_id="INV2-AAAA-BBBB-CCCC-DDDD", sent=True, letter_sent=True)
    user = SimpleNamespace(role="manager", id="test-user")
    api = SimpleNamespace(user=user, state=state, result=result, posts=[], cache={}, config="one")
    app = FastAPI()
    app.include_router(service.router)
    app.dependency_overrides[current_user] = lambda: user
    app.dependency_overrides[get_db] = lambda: Mock()
    monkeypatch.setattr(
        service,
        "connection_settings",
        lambda db: (("https://one.example.test", "reader", "fake"), api.config),
    )
    cache = Mock()
    cache.setex.side_effect = lambda k, ttl, v: api.cache.update({k: v.encode()})
    cache.getdel.side_effect = lambda k: api.cache.pop(k, None)
    monkeypatch.setattr(service, "redis_client", cache)

    def handle(request):
        assert request.url.path == "/hs/koravto/order-supplement"
        if request.method == "GET":
            assert request.url.params["id"] == ORDER
            if api.state is None:
                return httpx.Response(404, text="Unknown resource")
            return httpx.Response(200, json=state)
        assert request.method == "POST"
        api.posts.append(json.loads(request.content))
        return httpx.Response(200, json=result)

    real_client = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handle), **kw)
    )
    with TestClient(app) as api.client:
        yield api


def preview(api):
    response = api.client.post(URL + "/preview", json=DRAFT)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert not api.posts
    return response.json()


def confirm(api, data, path=URL, **options):
    body = dict(token=data["token"], confirmed=True, replace=False) | options
    return api.client.post(path + "/confirm", json=body)


@pytest.mark.parametrize("role", ["manager", "admin"])
def test_preview_only_sends_on_explicit_single_use_confirmation(api, role):
    api.user.role = role
    state = api.client.get(URL)
    assert state.headers["cache-control"] == "no-store"
    assert state.json()["reasons"] == [dict(id=REASON, name="Доставка")]
    data = preview(api)
    assert data["amount"] == "12.30" and data["letter"] == "Test, #42: 12.30 USD"
    assert data["email"] == "a@example.test"
    assert b"a@example.test" not in next(iter(api.cache.values()))
    assert confirm(api, data, amount="13.00").status_code == 422
    assert not api.posts
    sent = confirm(api, data)
    assert sent.status_code == 200 and sent.json()["warning"] is False
    assert confirm(api, data).status_code == 409
    (payload,) = api.posts
    for field in ("email", "amount", "purpose", "note", "letter", "reason"):
        assert payload[field] == data[field]
    assert payload["id"] == ORDER and payload["reason_id"] == REASON


def test_preview_cannot_be_used_by_another_user_order_or_connection(api):
    data = preview(api)
    api.user.id = "other"
    assert confirm(api, data).status_code == 409
    api.user.id = "test-user"
    assert confirm(api, data, URL.replace(ORDER, str(uuid4()))).status_code == 409
    api.config = "two"
    assert confirm(api, data).status_code == 409
    assert not api.posts


def test_permission_required_for_all_actions(api):
    data = preview(api)
    api.user.role = "staff"
    assert api.client.get(URL).status_code == 403
    assert api.client.post(URL + "/preview", json=DRAFT).status_code == 403
    assert confirm(api, data).status_code == 403
    assert not api.posts


@pytest.mark.parametrize(
    "change",
    [{"amount": v} for v in ("0", "-1", "12.345", "1e2", "100000000", 12.3)]
    + [dict(note="a" * 401), dict(purpose=" "), dict(email="b@example.test"), dict(letter="test")],
)
def test_input_validation(api, change):
    assert api.client.post(URL + "/preview", json=DRAFT | change).status_code == 422
    assert not api.posts and not api.cache


@pytest.mark.parametrize(
    "change,code",
    [
        (dict(can_write=False), 403),
        (dict(version="v2"), 409),
        (dict(reasons=[]), 409),
        (dict(email=""), 422),
        (dict(id=str(uuid4())), 502),
    ],
)
def test_invalid_order_or_reason_stops_preview(api, change, code):
    api.state.update(change)
    assert api.client.post(URL + "/preview", json=DRAFT).status_code == code
    assert not api.posts and not api.cache


def test_new_invoice_requires_separate_consent(api):
    api.state.update(invoice_id="INV2-OLD1-OLD2-OLD3-OLD4", sent=True)
    data = preview(api)
    assert data["previous_invoice_id"] == api.state["invoice_id"]
    assert confirm(api, data, confirmed=False, replace=True).is_client_error
    assert confirm(api, preview(api)).is_client_error
    assert confirm(api, preview(api), replace=True).status_code == 200
    assert len(api.posts) == 1


def test_uncertain_response_hides_details_and_cannot_be_replayed(api):
    api.result.update(id=str(uuid4()), error="private-value")
    data = preview(api)
    response = confirm(api, data)
    assert response.status_code == 502 and "private-value" not in response.text
    assert confirm(api, data).status_code == 409
    assert len(api.posts) == 1


@pytest.mark.parametrize("sent", [False, True])
def test_unconfirmed_delivery_warns_without_automatic_retry(api, sent):
    api.result.update(sent=sent, letter_sent=False)
    response = confirm(api, preview(api))
    assert response.status_code == 200 and response.json()["warning"] is True
    assert len(api.posts) == 1


def test_confirmation_fails_closed_when_cache_is_down(api):
    data = preview(api)
    service.redis_client.getdel.side_effect = service.RedisError("private-value")
    response = confirm(api, data)
    assert response.status_code == 503 and "private-value" not in response.text
    assert not api.posts


def test_order_number_fallback_and_line_breaks(api):
    api.state["channel"] = ""
    api.state["reasons"][0]["template"] = " {Клиент}\r\n{Заказ}\r\n{СуммаДоплаты} "
    data = preview(api)
    assert data["letter"] == "Test\nINV-1\n12.30"
    assert confirm(api, data).status_code == 200
    assert api.posts[0]["letter"] == data["letter"]


def test_before_1c_update(api):
    api.state = None
    response = api.client.get(URL)
    assert response.status_code == 503
    assert response.json()["detail"] == service.LEGACY
