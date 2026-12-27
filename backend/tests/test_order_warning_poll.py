"""Initial, disabled and re-enabled runs must never trigger historical warnings."""
import os
import sqlite3
from datetime import timedelta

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
            assert fresh["number"] in notice.payload["copy_body"]
            assert db.scalar(select(Message.id)) is None
