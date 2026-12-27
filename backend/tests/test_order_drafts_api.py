"""Synthetic WhatsApp conversations only. No worker, network translator or delivery adapter."""

import os
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.auth import current_user
from app.api.inbox import pending_draft
from app.api.order_drafts import router
from app.core.db import SessionLocal, get_db
from app.models import AIDraft, Conversation, Customer, Message, OrderWarning, User, now, uid
from app.services.ai import current, enqueue_draft
from app.services.response_state import acknowledge_reply
from tests.isolated_database import isolated_database

pytestmark = pytest.mark.skipif(os.getenv("CRM_INTEGRATION_TEST") != "1", reason="isolated PostgreSQL")
BODY = "Hello!\n\nOrder #9091\n• XX123 — TEST PART\n"
SEND = {"source_language": "en", "target_language": "en"}


@pytest.fixture(scope="module")
def database():
    with isolated_database():
        yield


@pytest.fixture
def case(database, monkeypatch):
    calls = []

    async def translate(value, source, target):
        calls.append((value, source, target))
        return target + " " + value

    monkeypatch.setattr("app.services.translations.translate_text", translate)
    monkeypatch.setattr("app.api.order_drafts.emit", lambda *args, **kwargs: None)
    monkeypatch.setattr("app.api.order_drafts.rate_limit", lambda *args: None)

    with SessionLocal.begin() as db:
        user = User(email=uid() + "@example.invalid", password_hash=uid(), role="manager",
                    manager_language="ru", display_name="Test")
        customer = Customer(language="es")
        db.add_all([user, customer])
        db.flush()
        chat = Conversation(channel_id=uid(), chat_id=uid(), customer_id=customer.id,
                            inbound_seq=1, unread_count=1)
        db.add(chat)
        db.flush()
        inbound = Message(conversation_id=chat.id, channel_id=chat.channel_id, external_id=uid(),
                          direction="in", author_type="customer", inbound_seq=1, body="Question")
        db.add(inbound)
        db.flush()
        ordinary = enqueue_draft(db, inbound)
        ordinary.body, ordinary.state = "Answer", "ready"
        row = OrderWarning(id=uid(), conversation_id=chat.id, decision="pending", number="9091",
                           body=BODY, basis={"market_added": ["rhd"]}, expires_at=now() + timedelta(days=14))
        db.add(row)
        db.flush()

    def actor(db=Depends(get_db)):
        return db.get(User, user.id)

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[current_user] = actor
    with TestClient(app) as client:
        yield SimpleNamespace(
            client=client, actor=user.id, cid=chat.id, ordinary=ordinary.id, order=row.id,
            listing=f"/api/conversations/{chat.id}/order-drafts", calls=calls,
            send=f"/api/order-drafts/{row.id}/send", reject=f"/api/order-drafts/{row.id}/reject",
        )


def outgoing(db, case):
    return db.scalars(select(Message).where(
        Message.conversation_id == case.cid, Message.direction == "out"
    )).all()


def test_preview_is_cached_and_explicit_send_preserves_incoming_draft(case):
    preview = case.client.get(case.listing).json()["items"]
    assert len(preview) == 1
    item = preview[0]
    assert item["text"] == "ru " + BODY and item["language"] == "ru"
    assert item["client_text"] == "es " + BODY and item["client_language"] == "es"
    assert item["english_text"] == BODY and item["basis"] == {"market_added": ["rhd"]}
    assert case.client.get(case.listing).json()["items"] == preview
    with SessionLocal() as db:
        assert outgoing(db, case) == []
    request = {"source_language": "ru", "target_language": "es", "final_text": item["text"]}
    response = case.client.post(case.send, json=request)
    assert response.status_code == 200, response.text
    mid = response.json()["id"]
    assert case.client.post(case.send, json=request).json()["id"] == mid
    assert case.client.post(case.send, json=SEND).status_code == 409
    assert case.client.post(case.reject, json={}).status_code == 409
    assert case.client.get(case.listing).json() == {"items": []}
    assert case.calls == [(BODY, "en", "ru"), (BODY, "en", "es")]
    with SessionLocal() as db:
        msg, = outgoing(db, case)
        assert msg.author_type == "user" and msg.status == "queued" and msg.id == mid
        assert msg.reply_through_seq == 0 and msg.body.startswith("ru " + BODY)
        assert msg.delivery_body.startswith("es " + BODY)
        assert msg.delivery_body.count("Best regards, Test CRDI.ONLINE") == 1
        row = db.get(OrderWarning, case.order)
        assert row.decision == "sent" and row.decided_by == case.actor and row.message_id == mid
        ordinary = db.get(AIDraft, case.ordinary)
        chat = db.get(Conversation, case.cid)
        assert ordinary.decision == "pending" and current(db, ordinary, chat)
        msg.status = "sent"
        acknowledge_reply(db, chat, msg)
        assert (chat.answered_seq, chat.unread_count) == (0, 1)
        assert current(db, ordinary, chat)


def test_edit_requires_confirmation_and_translates_the_confirmed_text(case):
    request = {**SEND, "target_language": "fr", "final_text": BODY.replace("9091", "8081")}
    response = case.client.post(case.send, json=request)
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "confirm_draft_values" and not case.calls
    request["value_confirmation"] = detail["confirmation"]
    tampered = {**request, "final_text": BODY.replace("9091", "7071")}
    assert case.client.post(case.send, json=tampered).status_code == 409
    assert case.client.post(case.send, json=request).status_code == 200
    assert case.calls == [(request["final_text"], "en", "fr")]
    with SessionLocal() as db:
        assert db.get(OrderWarning, case.order).decision == "edited"
        msg, = outgoing(db, case)
        assert msg.delivery_body.startswith("fr " + request["final_text"])


def test_rejection_and_chat_filter_are_independent_of_ordinary_draft(case):
    query = select(pending_draft()).select_from(Conversation).where(Conversation.id == case.cid)
    with SessionLocal.begin() as db:
        db.get(AIDraft, case.ordinary).decision = "superseded"
        assert db.scalar(query)
    assert case.client.get(case.listing).json()["items"][0]["id"] == case.order
    assert case.client.post(case.reject, json={}).status_code == 200
    assert case.client.post(case.reject, json={}).status_code == 200
    assert case.client.post(case.send, json=SEND).status_code == 409
    with SessionLocal() as db:
        assert not db.scalar(query)
        assert db.get(OrderWarning, case.order).decision == "rejected"
        assert not outgoing(db, case)


@pytest.mark.parametrize("old", [False, True])
def test_expired_orders_cannot_be_sent_or_rejected(case, old):
    with SessionLocal.begin() as db:
        row = db.get(OrderWarning, case.order)
        if old:
            row.created_at = now() - timedelta(days=15)
        else:
            row.expires_at = now() - timedelta(minutes=1)
    assert case.client.get(case.listing).json() == {"items": []}
    assert case.client.post(case.send, json=SEND).status_code == 409
    assert case.client.post(case.reject, json={}).status_code == 409
    assert not case.calls


def test_read_only_user_cannot_make_decisions(case):
    with SessionLocal.begin() as db:
        db.get(User, case.actor).role = "viewer"
    assert case.client.get(case.listing).status_code == 403
    assert case.client.post(case.send, json=SEND).status_code == 403
    assert case.client.post(case.reject, json={}).status_code == 403


def test_bad_translation_cannot_reach_outbox(case, monkeypatch):
    async def wrong_number(value, source, target):
        return value.replace("9091", "9999")

    monkeypatch.setattr("app.services.translations.translate_text", wrong_number)
    item, = case.client.get(case.listing).json()["items"]
    assert item["language"] == "en" and item["text"] == BODY and item["client_text"] is None
    response = case.client.post(case.send, json={**SEND, "target_language": "es"})
    assert response.status_code == 422 and response.json()["detail"]["code"] == "translation_values"
    with SessionLocal() as db:
        assert db.get(OrderWarning, case.order).decision == "pending"
        assert not outgoing(db, case)


def test_concurrent_rejection_wins_during_translation(case, monkeypatch):
    async def rejected_in_another_tab(value, source, target):
        with SessionLocal.begin() as db:
            db.get(OrderWarning, case.order).decision = "rejected"
        return value

    monkeypatch.setattr("app.services.translations.translate_text", rejected_in_another_tab)
    assert case.client.post(case.send, json={**SEND, "target_language": "es"}).status_code == 409
    with SessionLocal() as db:
        assert not outgoing(db, case)
