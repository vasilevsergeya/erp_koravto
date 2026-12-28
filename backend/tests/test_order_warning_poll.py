"""Initial, disabled and re-enabled runs must never trigger historical warnings."""
import os
import sqlite3
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import Message, Notification, OrderWarning, Setting, User, now, uid
from app.services import order_warnings as service
from app.services.ai_config import AIConfig
from tests.isolated_database import isolated_database
from tests.test_onec_orders import detail, row


def test_scan_reconciles_count_change_beyond_the_most_recent_page(monkeypatch):
    first = [row() for _ in range(100)]
    last = row()
    def fetch(link, params):
        page = params["page"]
        return dict(page=page, page_size=100, total=101, orders=first if page == 1 else [last])
    monkeypatch.setattr(service, "fetch_connected", fetch)
    known = {x["id"] for x in first}
    rows, total = service.scan(None, {"baseline": "done", "total": 100}, known)
    assert total == 101 and rows.keys() - known == {last["id"]}
    last["id"] = first[0]["id"]
    with pytest.raises(ValueError):
        service.scan(None, {}, set())


def test_6001_orders_reconcile_once_per_seoul_night_and_on_activation(monkeypatch):
    clock = datetime(2026, 12, 27, 16, 10, tzinfo=UTC)  # 01:10 on Dec 28 in Seoul
    cfg = AIConfig()
    invoices = [row() for _ in range(6001)]
    calls = []

    def fetch(link, params):
        calls.append(params["page"])
        start = (params["page"] - 1) * 100
        return dict(**params, total=len(invoices), orders=invoices[start:start + 100])

    # Existing order IDs and an old poll record, before the nightly marker existed.
    state = Setting(key=service.POLL, value={
        "started": (clock - service.INTERVAL).isoformat(), "baseline": "done",
        "source": "test", "total": len(invoices), "full": False,
    })
    db = MagicMock()
    db.get.return_value = state
    db.scalars.return_value = {x["id"] for x in invoices}
    monkeypatch.setattr(service, "SessionLocal", lambda: db)
    db.__enter__.return_value = db
    monkeypatch.setattr(service, "settings", lambda db: cfg)
    monkeypatch.setattr(service, "now", lambda: clock)
    monkeypatch.setattr(service, "connection_settings", lambda db: (("test",), "test"))
    monkeypatch.setattr(service, "fetch_connected", fetch)

    def check(elapsed, pages):
        nonlocal clock
        clock += elapsed
        calls.clear()
        service.poll()
        assert calls == list(range(1, pages + 1))

    check(timedelta(), 1)
    check(timedelta(seconds=599), 0)
    check(timedelta(seconds=1), 1)
    for _ in range(3):
        check(service.INTERVAL, 1)
    check(service.INTERVAL, 61)  # 02:00
    assert state.value["last_nightly"] == "2026-12-28"
    for _ in range(5):
        check(service.INTERVAL, 1)
    check(timedelta(hours=23, minutes=15), 61)  # next night at 02:05
    check(service.INTERVAL, 1)
    invoices.pop()
    check(service.INTERVAL, 60)  # unexpected deletion, even after the nightly run
    check(service.INTERVAL, 1)
    cfg.order_warnings_enabled = False
    service.reset_baseline(db)
    check(timedelta(seconds=20), 0)
    cfg.order_warnings_enabled = True
    service.reset_baseline(db)
    check(timedelta(seconds=20), 60)
    check(service.INTERVAL, 1)


@pytest.mark.skipif(os.getenv("CRM_INTEGRATION_TEST") != "1", reason="isolated PostgreSQL")
def test_247_248_baseline_restart_toggle_and_retry(monkeypatch, tmp_path):
    clock = now()
    cfg = AIConfig()
    calls = []
    invoices = [row()]
    fresh = detail()
    fresh.update(country="US", items=[{**fresh["items"][0], "description": "CRASH PAD ASSY-MAIN"}])
    catalog = tmp_path / "fake.db"
    with sqlite3.connect(catalog) as conn:
        conn.execute("CREATE TABLE articles(part_number text, nomenclature_type text, english_name text)")
    failure = True
    def fetch(link, params):
        calls.append(params)
        if "id" in params:
            assert params["id"] == fresh["id"]
            if failure:
                raise TimeoutError
            return fresh
        return dict(**params, total=len(invoices), orders=invoices)
    monkeypatch.setattr(service, "CATALOG", catalog)
    monkeypatch.setattr(service, "settings", lambda db: cfg)
    monkeypatch.setattr(service, "now", lambda: clock)
    monkeypatch.setattr(service, "connection_settings", lambda db: (("test",), "test"))
    monkeypatch.setattr(service, "fetch_connected", fetch)
    monkeypatch.setattr(service, "emit", lambda *a, **k: None)
    with isolated_database():
        with SessionLocal.begin() as db:
            db.add(User(email=uid()+"@example.invalid", password_hash=uid(), role="manager"))
        service.poll()
        clock += timedelta(seconds=599)
        service.poll()
        assert len(calls) == 1
        with SessionLocal.begin() as db:
            assert db.get(Setting, service.POLL).value["total"] == 1
            assert db.get(OrderWarning, invoices[0]["id"]).decision == "seen"
            cfg.order_warnings_enabled = False
            service.reset_baseline(db)
        clock += timedelta(minutes=11)
        invoices.append(row())
        service.poll()
        assert len(calls) == 1
        cfg.order_warnings_enabled = True
        service.poll()
        assert len(calls) == 2
        with SessionLocal() as db:
            assert db.get(OrderWarning, invoices[1]["id"]).decision == "seen"
            assert db.scalar(select(Notification.id)) is None
        invoices.append(fresh)
        clock += timedelta(minutes=10)
        service.poll()
        with SessionLocal() as db:
            assert not db.get(OrderWarning, fresh["id"])
        clock += timedelta(minutes=10)
        failure = False
        service.poll()
        clock += timedelta(minutes=10)
        service.poll()
        with SessionLocal() as db:
            assert db.get(OrderWarning, fresh["id"]).decision == "notice"
            notice = db.scalars(select(Notification)).one()
            assert fresh["channel"] in notice.payload["copy_body"]
            assert fresh["number"] not in notice.payload["copy_body"]
            assert db.scalar(select(Message.id)) is None
