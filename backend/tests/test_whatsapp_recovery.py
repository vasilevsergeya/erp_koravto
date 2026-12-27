import os
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app import whatsapp_recovery as recovery
from app.core.db import SessionLocal
from app.models import AIDraft, AIUsage, Conversation, Message, Setting, now, uid
from tests.isolated_database import isolated_database


def seed(db, *, days=1, state="waiting_us", chat_type="whatsapp",
         decision="superseded", reason="manual_reply", reply="whatsapp_auto"):
    chat = Conversation(channel_id=uid(), chat_id=uid(), state=state, chat_type=chat_type)
    db.add(chat)
    db.flush()
    at = now() - timedelta(days=days)
    msg = Message(conversation_id=chat.id, channel_id=chat.channel_id, external_id=uid(),
                  direction="in", author_type="customer", created_at=at, body="Test question")
    db.add(msg)
    db.flush()
    db.add(Message(conversation_id=chat.id, channel_id=chat.channel_id, external_id=uid(),
                   direction="out", author_type=reply, created_at=at + timedelta(seconds=1),
                   status="sent", body="Test message"))
    db.add(AIDraft(conversation_id=chat.id, inbound_id=msg.id, decision=decision, reason=reason,
                   state="off", created_at=at + timedelta(seconds=2)))
    db.flush()
    return chat.id


@pytest.mark.skipif(os.getenv("CRM_INTEGRATION_TEST") != "1", reason="isolated PostgreSQL")
def test_recovery_is_atomic_limited_and_reports_only_its_own_drafts(monkeypatch):
    with isolated_database(), SessionLocal() as db:
        manual = seed(db)
        empty = seed(db, decision="pending", reason="empty_customer_block")
        seed(db, days=8)
        seed(db, state="waiting_customer")
        seed(db, chat_type="email")
        seed(db, decision="pending", reason="")
        seed(db, decision="superseded", reason="empty_customer_block")
        seed(db, decision="rejected")
        for author in ("user", "employee_phone", "ai"):
            seed(db, reply=author)
        db.commit()
        assert recovery.recover(db) == {"status": "preview", "chats": 2}
        assert recovery.recover(db, report_only=True) == {"status": "not_applied"}
        assert recovery.LIMIT == 300
        with monkeypatch.context() as m:
            m.setattr(recovery, "LIMIT", 1)
            assert recovery.recover(db, apply=True) == {"status": "over_limit", "chats": 2}
        assert db.get(Setting, recovery.RECEIPT) is None
        before = db.scalar(select(func.count()).select_from(Message))
        assert recovery.recover(db, apply=True) == {"status": "applied", "chats": 2}
        db.rollback()
        assert recovery.recover(db, apply=True) == {"status": "applied", "chats": 2}
        db.commit()
        drafts = db.scalars(select(AIDraft).where(AIDraft.generation == 2)).all()
        assert {d.conversation_id for d in drafts} == {manual, empty}
        assert all(d.decision == "pending" and d.state == "queued" and not d.policy for d in drafts)
        assert all(d.message_id is None and d.auto_at is None for d in drafts)
        drafts[0].state, drafts[0].policy = "ready", {"kind": "template"}
        db.add(AIUsage(draft_id=drafts[0].id, model="test", purpose="draft", tokens_in=12,
                       tokens_out=7, cost_usd=Decimal("0.00012345")))
        db.add(AIUsage(model="test", purpose="unrelated", tokens_in=800))
        db.commit()
        result = recovery.recover(db, report_only=True)
        assert result["outcomes"] == {"template": 1, "queued": 1}
        assert result["cost_usd"] == "0.00012345" and result["calls"] == 1
        assert (result["tokens_in"], result["tokens_out"]) == (12, 7)
        assert recovery.recover(db, apply=True) == result
        assert db.scalar(select(func.count()).select_from(Message)) == before
