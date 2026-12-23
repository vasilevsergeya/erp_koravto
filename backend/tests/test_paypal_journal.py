"""PayPal settings and encrypted journal, without PayPal, PostgreSQL or Redis."""

import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

os.environ.setdefault("PUBLIC_URL", "https://erp.example.test")
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://test:test@localhost/test")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/15")
os.environ.setdefault("SECRET_KEY", "01" * 32)
os.environ.setdefault("MASTER_ENCRYPTION_KEY", "02" * 32)

from app.api.auth import current_user
from app.api.paypal import router
from app.core import settings
from app.core.db import get_db
from app.integrations import paypal
from app.models import AuditEvent, Setting
from app.services import paypal_journal as journal

CONNECTION = "/api/settings/paypal/connection"
CHECK = "/api/settings/paypal/check"
JOURNAL = "/api/paypal/journal"
SYNC = "/api/paypal/sync"
KEYS = dict(environment="live", client_id="synthetic-client-id", client_secret="synthetic-secret")
DAY = dict(date_from="2026-03-01", date_to="2026-03-01")
START = datetime(2026, 2, 28, 15, tzinfo=UTC)  # Midnight on March 1 in Seoul.


@compiles(JSONB, "sqlite")
def json_as_text(type_, compiler, **kw):
    return "JSON"


@pytest.fixture
def api(monkeypatch):
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    for model in (Setting, AuditEvent, journal.PayPalDay):
        model.__table__.create(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)

    def database():
        with sessions() as db:
            yield db

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = database
    user = SimpleNamespace(role="admin", id="test-admin")
    app.dependency_overrides[current_user] = lambda: user
    fetch = AsyncMock(return_value=paypal.Report([]))
    monkeypatch.setattr(paypal, "fetch_transactions", fetch)
    monkeypatch.setattr(settings, "redis_client", Mock())
    monkeypatch.setattr(journal, "SessionLocal", sessions)
    monkeypatch.setattr(journal, "now", lambda: START + timedelta(days=3))
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, user=user, fetch=fetch, sessions=sessions)
    engine.dispose()


def movement(txid, code, amount, *, seconds=0, fee="0", status="S", currency="USD", **fields):
    at = START + timedelta(seconds=seconds)
    net = Decimal(amount) + Decimal(fee)
    return (
        dict(
            transaction_id=txid,
            event_code=code,
            status=status,
            occurred_at=at,
            updated_at=at,
            currency=currency,
            gross=Decimal(amount),
            fee=Decimal(fee),
            net=net,
            direction="income" if net > 0 else "expense" if net < 0 else "zero",
            payer_name="",
            payer_email="",
            invoice_id="",
            reference_id="",
            subject="",
        )
        | fields
    )


def connect(api):
    response = api.client.put(CONNECTION, json=KEYS)
    assert response.status_code == 200 and response.json()["configured"]
    api.fetch.assert_awaited_once()
    api.fetch.reset_mock()
    return response


def read(api, **params):
    response = api.client.get(JOURNAL, params=DAY | params)
    assert response.status_code == 200
    return response.json()


def test_access(api):
    client = api.client
    for status in (403, 401):
        api.user.role = "manager"
        if status == 401:
            del client.app.dependency_overrides[current_user]
        assert client.get(CONNECTION).status_code == status
        assert client.put(CONNECTION, json=KEYS).status_code == status
        assert client.post(CHECK).status_code == status
        assert client.get(JOURNAL, params=DAY).status_code == status
        assert client.post(SYNC, json=DAY).status_code == status
    api.fetch.assert_not_awaited()


def test_not_configured_and_rejected_connection(api):
    client = api.client
    assert not client.get(CONNECTION).json()["configured"]
    assert not read(api)["configured"]
    assert client.post(SYNC, json=DAY).status_code == 409
    assert client.post(CHECK).status_code == 409
    assert client.put(CONNECTION, json={"environment": "live"}).status_code == 422
    api.fetch.assert_not_awaited()
    api.fetch.side_effect = paypal.PayPalError("Transaction Search", 403)
    assert client.put(CONNECTION, json=KEYS).status_code == 502
    assert not client.get(CONNECTION).json()["configured"]


def test_settings_are_masked_and_failed_rotation_keeps_working_credentials(api):
    client = api.client
    saved = connect(api)
    for response in (saved, client.get(CONNECTION)):
        assert KEYS["client_secret"] not in response.text
        assert KEYS["client_id"] not in response.text
        assert response.json()["client_id_hint"]
    with api.sessions() as db:
        setting = db.scalars(select(Setting)).one()
        assert setting.is_secret and "encrypted" in setting.value
        assert KEYS["client_secret"] not in str(setting.value)
        assert db.scalars(select(AuditEvent).where(AuditEvent.user_id == api.user.id)).first()
    assert client.put(CONNECTION, json={"environment": "sandbox"}).status_code == 422
    assert (
        client.put(CONNECTION, json=dict(environment="live", client_id="another")).status_code
        == 422
    )
    api.fetch.assert_not_awaited()
    api.fetch.side_effect = paypal.PayPalError("Invalid credentials", 401)
    assert (
        client.put(CONNECTION, json=dict(environment="live", client_secret="bad")).status_code
        == 502
    )
    api.fetch.side_effect = None
    assert client.put(
        CONNECTION, json=dict(environment="live", client_id="", client_secret="")
    ).is_success
    assert client.post(CHECK).json()["ok"]
    assert api.fetch.await_args.args[:3] == (KEYS["client_id"], KEYS["client_secret"], "live")


def test_sync_boundaries_pagination_currency_totals_and_filtering(api):
    connect(api)
    api.fetch.return_value = paypal.Report(
        [
            movement("SALE", "T0006", "10.11", fee="-0.51", payer_email="test@example.test"),
            movement("HOLD", "T1110", "-2", seconds=5, status="P"),
            movement("RELEASE", "T1111", "1.25", seconds=8, status="D"),
            movement("FX", "T0200", "-3.03", seconds=9),
            movement("FX", "T0200", "4050", seconds=9, currency="KRW"),
            movement("REFUND", "T1107", "-1.05", seconds=86399, reference_id="ORIGINAL"),
        ]
    )
    for _ in range(2):
        result = api.client.post(SYNC, json=DAY).json()
        assert result["ok"] and result["count"] == 6
    assert api.fetch.await_args.args[-2:] == (START, START + timedelta(days=1))
    page = read(api, page_size=1)
    assert page["complete"] and page["synced_at"] and not page["error"]
    assert page["total"] == 6
    assert [row["transaction_id"] for row in page["items"]] == ["REFUND"]
    assert set(page["currencies"]) == {"USD", "KRW"}
    totals = {row["currency"]: row for row in page["totals"]}
    assert Decimal(totals["KRW"]["net"]) == 4050
    usd = totals["USD"]
    for field, amount in dict(income="11.36", expense="6.08", fee="-0.51", net="4.77").items():
        assert isinstance(usd[field], str) and Decimal(usd[field]) == Decimal(amount)
    assert read(api, page=6, page_size=1)["items"][0]["transaction_id"] == "SALE"
    assert read(api, q="EXAMPLE.TEST")["total"] == 1
    assert read(api, q="original")["items"][0]["transaction_id"] == "REFUND"
    outgoing = read(api, currency="USD", direction="expense")
    assert outgoing["total"] == 3 and Decimal(outgoing["totals"][0]["net"]) == Decimal("-6.08")
    assert not read(api, date_to="2026-03-02")["complete"]
    assert api.fetch.await_count == 2  # Only explicit syncs contact PayPal.


def test_errors_preserve_rows_and_new_account_cannot_read_them(api):
    connect(api)
    api.fetch.return_value = paypal.Report([movement("A", "T0006", "0.01")])
    assert api.client.post(SYNC, json=DAY).is_success
    before = read(api)
    api.fetch.side_effect = paypal.PayPalError("Unavailable", 503)
    assert api.client.post(SYNC, json=DAY).status_code == 502
    after = read(api)
    assert after["error"] and after["items"] == before["items"]
    assert after["synced_at"] == before["synced_at"]
    api.fetch.side_effect = None
    api.fetch.return_value = paypal.Report([])
    assert api.client.put(CONNECTION, json=KEYS | {"client_id": "different-client"}).is_success
    assert not read(api)["items"] and not read(api)["complete"]
    assert api.client.post(SYNC, json=DAY).is_success
    assert read(api)["complete"] and read(api)["total"] == 0


def test_background_refresh_and_overlap_in_database_timezone(api, monkeypatch):
    journal.refresh_recent()
    api.fetch.assert_not_awaited()
    connect(api)
    at = journal.now()
    api.fetch.return_value = paypal.Report(
        [movement("A", "T0006", "0.01", payer_name="Test Counterparty")]
    )
    journal.refresh_recent()
    assert api.fetch.await_args.args[-2:] == (at - timedelta(days=29), at)
    assert api.client.get(JOURNAL).json()["complete"]

    date = START.astimezone(journal.KST).date()
    with api.sessions() as db:
        cfg = journal.connection(db)
        day = db.get(journal.PayPalDay, (cfg.account, date))
        assert "Test Counterparty" not in day.payload
        # PostgreSQL may return timestamptz in Seoul time, while SQLite strips offsets.
        day.attempted_at = at.astimezone(journal.KST)
        monkeypatch.setattr(journal, "now", lambda: at + timedelta(minutes=30))
        api.fetch.return_value = paypal.Report([movement("B", "T0006", "0.02")])
        journal.sync(db, cfg, date, date)
    assert read(api)["items"][0]["transaction_id"] == "B"
    # A slow request started before the newer sync must not overwrite it.
    monkeypatch.setattr(journal, "now", lambda: at + timedelta(minutes=29))
    api.fetch.return_value = paypal.Report([])
    assert api.client.post(SYNC, json=DAY).is_success
    assert read(api)["items"][0]["transaction_id"] == "B"


def test_invalid_dates_never_reach_paypal(api):
    connect(api)
    for start in ("2026-03-02", "2026-01-29"):
        period = DAY | {"date_from": start}
        assert api.client.post(SYNC, json=period).status_code == 422
        assert api.client.get(JOURNAL, params=period).status_code == 422
    api.fetch.assert_not_awaited()


def test_older_paypal_snapshot_cannot_erase_a_release(api, monkeypatch):
    connect(api)
    at = journal.now()
    release = movement("HOLD", "T1111", "3.20", status="D")
    api.fetch.return_value = paypal.Report([release], at - timedelta(hours=1))
    assert api.client.post(SYNC, json=DAY).is_success
    previous = read(api)
    monkeypatch.setattr(journal, "now", lambda: at + timedelta(minutes=5))
    api.fetch.return_value = paypal.Report([], at - timedelta(hours=2))
    assert api.client.post(SYNC, json=DAY).json()["count"] == 1
    assert read(api) == previous


def test_linked_payment_search_and_private_invoice_key(api, monkeypatch):
    connect(api)
    order_id = "12345678-4321-4521-aa88-123456789012"
    attachment = Mock()

    def attach(db, rows, start, end):
        attachment(start, end)
        assert rows[0]["_paypal_invoice"].startswith("INV2-")
        rows[0].update(order_id=order_id, order_number="00НФ-001234")

    monkeypatch.setattr(journal, "attach_orders", attach)
    api.fetch.return_value = paypal.Report(
        [
            movement("ABC123", "T0006", "5.00", _paypal_invoice="INV2-AAAA-0000-BBBB-1111"),
            movement("ABC124", "T1107", "-1.00"),
        ]
    )
    assert api.client.post(SYNC, json=DAY).is_success
    assert read(api)["total"] == 2
    assert "_paypal_invoice" not in api.client.get(JOURNAL, params=DAY).text
    result = read(api, q="нф-001234")
    assert result["total"] == 1
    assert result["items"][0]["order_id"] == order_id
    assert result["items"][0]["order_number"] == "00НФ-001234"
    attachment.assert_called_once()
