"""One-time rebuild, isolated inbox. No network or provider calls."""

import os
from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select

from app import whatsapp_refresh as refresh
from app.core.db import SessionLocal
from app.models import AIDraft, Conversation, Message, now
from app.services.ai import source_hash
from tests.isolated_database import isolated_database
from tests.test_whatsapp_recovery import seed


def test_window_in_seoul():
    for hour, minute, expected in [(9, 59, True), (10, 0, False), (20, 29, False), (20, 30, True)]:
        assert refresh.night(datetime(2026, 12, 28, hour, minute, tzinfo=refresh.KST)) == expected


@pytest.mark.skipif(os.getenv("CRM_INTEGRATION_TEST") != "1", reason="isolated PostgreSQL")
def test_refresh_rechecks_current_row_and_restores_after_refusal(monkeypatch):
    monkeypatch.setattr(refresh, "night", lambda _: True)
    monkeypatch.setattr(refresh, "allowed", lambda _: True)
    with isolated_database(), SessionLocal() as db:
        def make(**kwargs):
            cid = seed(db, reason="", decision="pending", **kwargs)
            chat = db.get(Conversation, cid)
            chat.inbound_seq = 1
            prev = db.scalar(select(AIDraft).where(AIDraft.conversation_id == cid))
            prev.source_hash = source_hash(db.get(Message, prev.inbound_id))
            prev.policy = {"kind": "no_reply"}
            return chat, prev

        chat, old = make(days=12)
        _, edited = make()
        edited.final_manager_text = "modified"
        _, deleted = make()
        db.get(Message, deleted.inbound_id).deleted = True
        make(days=15)
        make(reply="employee_phone")
        make(reply="user")
        make(reply="ai")
        make(state="closed")
        make(chat_type="email")
        answered, _ = make()
        answered.answered_seq = 1
        other, _ = make(days=2)
        cutoff = now()
        _, recent = make()
        recent.created_at = now() + timedelta(seconds=1)
        db.commit()
        count = db.scalar(select(func.count()).select_from(Message))
        assert refresh.initialize(db, cutoff, False)[0] == 2
        total, rows = refresh.initialize(db, cutoff, True)
        assert total == 2 and rows[0].id == other.id
        db.commit()
        assert refresh.initialize(db, cutoff, True)[0] == "already_applied"
        other.state = "closed"
        db.commit()
        assert refresh.enqueue(db, rows[0], cutoff) is None
        first = refresh.enqueue(db, rows[1], cutoff)
        db.commit()
        assert old.decision == "superseded"
        assert refresh.finish(db, rows[1], first) is None
        draft = db.get(AIDraft, first)
        assert draft.auto_at is None and not draft.message_id
        draft.state = "ready"
        draft.policy = dict(mobis_requests=1, mobis_pauses=1)
        db.commit()
        assert refresh.finish(db, rows[1], first)[:2] == (True, True)
        db.commit()
        assert old.decision == "pending" and old.reason == ""
        second = refresh.enqueue(db, rows[1], cutoff)
        db.commit()
        replacement = db.get(AIDraft, second)
        replacement.state = "ready"
        replacement.policy = dict(kind="template", basis={"templates": {"T71": 1}},
                                  mobis_requests=2)
        db.commit()
        assert refresh.finish(db, rows[1], second)[:2] == (False, False)
        db.commit()
        assert refresh.enqueue(db, rows[1], cutoff) is None
        report = refresh.report(db)
        assert report["requests"] == 3 and report["pauses"] == 1
        assert report["updated"] == report["extras"]["T71"] == 1
        assert report["before"] == {"no_reply": 2}
        assert report["after"] == {"no_reply": 1, "template": 1}
        assert report["outgoing"] == 0
        assert db.scalar(select(func.count()).select_from(Message)) == count


@pytest.mark.parametrize("price,expected,attempts", [(0, "three_pauses", 3), (2, "budget", 1)])
def test_stop_conditions(monkeypatch, price, expected, attempts):
    from unittest.mock import MagicMock

    monkeypatch.setattr(refresh, "night", lambda _: True)
    monkeypatch.setattr(refresh, "allowed", lambda _: True)
    monkeypatch.setattr(refresh, "spend", lambda *_: 0)
    monkeypatch.setattr(refresh, "SessionLocal", MagicMock())
    monkeypatch.setattr(refresh, "redis_client", MagicMock(ttl=lambda _: -2))
    monkeypatch.setattr(refresh, "report", lambda db: {})
    monkeypatch.setattr(refresh, "time", MagicMock(sleep=lambda _: None, monotonic=lambda: 0))
    monkeypatch.setattr(refresh, "finish", lambda *_: (True, True, False, 0, price))
    enqueue = MagicMock(return_value="new")
    monkeypatch.setattr(refresh, "enqueue", enqueue)
    assert refresh.run([MagicMock(parts=False)] * 5, now()) == expected
    assert enqueue.call_count == attempts
