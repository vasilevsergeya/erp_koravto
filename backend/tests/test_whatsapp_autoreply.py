"""Cases 177–192. A disposable database, synthetic webhooks and no live transports."""

import asyncio
import os
from datetime import timedelta
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.api.ai import SummaryInput, conversation_summary, regenerate
from app.api.inbox import MessageInput, enqueue
from app.api.inbox_report import report
from app.core.db import SessionLocal
from app.models import (
    AIDraft,
    Conversation,
    Message,
    QuickReply,
    QuickReplyRevision,
    User,
    WebhookEvent,
    now,
    uid,
)
from app.services.ai import context_snapshot, current, process_draft
from app.services.ai_config import AIConfig
from app.services.draft_assembly import THANKS_KIND, Decision
from app.services.response_state import acknowledge_reply
from app.services.sales_drafts import collect
from app.services.whatsapp_auto import backfill
from app.workers.worker import process_webhook
from tests.isolated_database import isolated_database
from tests.test_sales_script_v32 import decision

pytestmark = pytest.mark.skipif(
    os.getenv("CRM_INTEGRATION_TEST") != "1", reason="requires isolated PostgreSQL"
)
QUESTION = "Can you check this item?"
AWAY = "Thank you for your message! Our team is currently out of the office"
WEEKEND = AWAY + " for the weekend."
CALLS = (
    "Hello! Thank you for contacting us. Unfortunately, we are unable to receive "
    "WhatsApp calls on this number."
)
AUTO = "whatsapp_auto"
PHONE = "employee_phone"
CFG = AIConfig(enabled=True)


@pytest.fixture(scope="module", autouse=True)
def manager():
    with isolated_database():
        with SessionLocal.begin() as db:
            user = User(email=uid() + "@example.invalid", password_hash=uid(), role="manager")
            db.add(user)
        yield user


async def receive(channel, chat, body, *, phone=False, kind="text", at=None, external_id=None):
    item = {
        "channelId": channel,
        "chatId": chat,
        "chatType": "whatsapp",
        "messageId": external_id or uid(),
        "status": "sent" if phone else "inbound",
        "isEcho": phone,
        "type": kind,
        "text": body,
        "dateTime": (at or now()).isoformat(),
    }
    with SessionLocal.begin() as db:
        event = WebhookEvent(payload={"messages": [item]})
        db.add(event)
    await process_webhook({"redis": AsyncMock()}, event.id)
    with SessionLocal() as db:
        assert db.get(WebhookEvent, event.id).state == "processed"
        return db.scalars(
            select(Message).where(
                Message.channel_id == channel, Message.external_id == item["messageId"]
            )
        ).one()


def echo(msg, body=WEEKEND, **kw):
    with SessionLocal() as db:
        chat = db.get(Conversation, msg.conversation_id).chat_id
    return asyncio.run(receive(msg.channel_id, chat, body, phone=True, **kw))


@pytest.fixture
def question():
    return asyncio.run(receive(uid(), uid(), QUESTION))


def pending(msg):
    with SessionLocal() as db:
        draft = db.scalars(
            select(AIDraft).where(
                AIDraft.conversation_id == msg.conversation_id, AIDraft.decision == "pending"
            )
        ).one()
        assert current(db, draft, db.get(Conversation, msg.conversation_id))
        return draft


def context(msg):
    with SessionLocal() as db:
        return collect(db, db.get(Conversation, msg.conversation_id), CFG)


def prepare(msg, *, interrupt=False):
    """Keep the real assembly guards, draft lease and final currency check."""
    draft = pending(msg)
    with SessionLocal() as db:
        chat = db.get(Conversation, msg.conversation_id).chat_id

    async def classify(*args, **kwargs):
        if interrupt:
            assert pending(msg).state == "generating"
            await receive(msg.channel_id, chat, WEEKEND, phone=True)
        return Decision(**decision())

    result = dict(kind="acknowledge", templates=[], removed={}, suggestions=[], rules=[])
    with (
        patch("app.services.ai.settings", return_value=CFG),
        patch("app.services.ai.get_setting", return_value=uid()),
        patch("app.services.ai.OpenAIAdapter.billed", return_value=AsyncMock()),
        patch("app.services.ai.emit"),
        patch("app.services.sales_drafts.active", return_value={"general": {"version": 1}}),
        patch("app.services.sales_drafts.classify", side_effect=classify) as classifier,
        patch("app.services.sales_drafts.select_reply", return_value=result),
        patch("app.services.translations.translate_text", new_callable=AsyncMock, return_value=""),
    ):
        asyncio.run(process_draft({}, draft.id))
        classifier.assert_awaited_once()
    ready = pending(msg)
    assert (ready.id, ready.state, ready.reason) == (draft.id, "ready", "")
    assert ready.body and ready.auto_at is None
    return ready


def answer(msg, manager, body):
    # Simulate the delivery confirmation before committing. No queued send is visible.
    with SessionLocal.begin() as db:
        chat = db.get(Conversation, msg.conversation_id)
        reply = enqueue(
            db, chat, MessageInput(client_id=uid(), text=body), manager, prepared=(body, "en", "en")
        )
        reply.status = "sent"
        acknowledge_reply(db, chat, reply)
        return reply


def test_177_question_then_away(question):
    first = pending(question)
    auto = echo(question, at=question.created_at + timedelta(seconds=1))
    assert auto.author_type == AUTO and auto.body == WEEKEND
    assert [m["id"] for m in context(question)["block"]] == [question.id]
    assert prepare(question).id == first.id


def test_178_question_and_album(question):
    echo(question)
    with SessionLocal() as db:
        chat = db.get(Conversation, question.conversation_id).chat_id
    images = [asyncio.run(receive(question.channel_id, chat, "", kind="image")) for _ in range(3)]
    ctx = context(question)
    assert [m["id"] for m in ctx["block"]] == [question.id, *(m.id for m in images)]
    assert ctx["features"]["photo"] and ctx["features"]["has_text"]
    assert prepare(question).reason != "photo_only"


def test_179_delayed_and_duplicate_echo(question):
    ready = prepare(question)
    auto = echo(question, at=now() + timedelta(hours=2))
    assert echo(question, external_id=auto.external_id).id == auto.id
    after = pending(question)
    assert (after.id, after.state, after.body) == (ready.id, "ready", ready.body)


def test_180_echo_during_generation(question):
    prepare(question, interrupt=True)
    with SessionLocal() as db:
        assert db.scalar(
            select(Message.author_type).where(
                Message.conversation_id == question.conversation_id, Message.direction == "out"
            )
        ) == AUTO


def test_181_prepare_button(question, manager):
    echo(question)
    with (
        SessionLocal() as db,
        patch("app.api.ai.rate_limit"),
        patch("app.api.ai.get_setting", return_value=uid()),
        patch("app.api.ai.settings", return_value=CFG),
        patch("app.api.ai.emit"),
    ):
        row = regenerate(question.conversation_id, manager, db)
    ready = prepare(question)
    assert ready.id == row["id"] and ready.policy["manual_requested"]
    assert ready.reason != "empty_customer_block"


@pytest.mark.parametrize(
    "body",
    [AWAY + " for the Christmas Holidays.", CALLS, "\n " + CALLS.upper().replace(" ", " \r\n ")],
    ids=["182-holidays", "183-calls", "184-whitespace-case"],
)
def test_known_messages(question, body):
    assert echo(question, body).author_type == AUTO
    assert pending(question).inbound_id == question.id


def test_185_personal_phone_reply(question):
    draft = pending(question)
    assert echo(question, "Checking the sample now.").author_type == PHONE
    with SessionLocal() as db:
        old = db.get(AIDraft, draft.id)
        assert (old.decision, old.reason) == ("superseded", "manual_reply")
    assert not context(question)["block"]


@pytest.mark.parametrize("days,expected", [(6, AUTO), (8, PHONE)], ids=["186-week", "187-expired"])
def test_distinct_other_chats(days, expected):
    channel, a, b, c = uid(), uid(), uid(), uid()
    body = "Our synthetic support office will reopen next week. " + uid()
    first = now() - timedelta(days=days)
    rows = [
        asyncio.run(receive(channel, chat, body, phone=True, at=first + timedelta(seconds=i)))
        for i, chat in enumerate((a, a, b))
    ]
    rows.append(asyncio.run(receive(channel, c, body, phone=True)))
    with SessionLocal() as db:
        assert [db.get(Message, m.id).author_type for m in rows] == [PHONE, PHONE, PHONE, expected]


def test_188_still_unanswered(question, manager):
    def state():
        with SessionLocal() as db:
            c = db.get(Conversation, question.conversation_id)
            return c.state, c.unread_count, c.inbound_seq, c.answered_seq

    before = state()
    echo(question)
    assert state() == before == ("waiting_us", 1, 1, 0)
    with SessionLocal() as db:
        db.get(Conversation, question.conversation_id).assignee_id = manager.id
        db.flush()
        day = question.created_at.astimezone(ZoneInfo("Asia/Seoul")).date()
        rows = report(day, day, manager, db)["rows"]
        assert len(rows) == 1 and rows[0]["unanswered"] == 1


def test_189_thanks_and_review(question, manager):
    draft = pending(question)
    sent = answer(question, manager, "Thank you.")
    with SessionLocal.begin() as db:
        code = uid()[:10]
        reply = QuickReply(template_code=code, title="Synthetic", body=sent.body)
        db.add(reply)
        db.flush()
        db.add(QuickReplyRevision(
            reply_id=reply.id, version=1, snapshot={"active": False, "kind": THANKS_KIND}
        ))
        row = db.get(AIDraft, draft.id)
        row.message_id = sent.id
        row.policy = {"kind": "template", "basis": {"templates": {code: 1}}}
    assert context(question)["last_reply_was_thanks"]
    echo(question, WEEKEND + " https://trustpilot.com/review/example.invalid")
    ctx = context(question)
    assert ctx["last_reply_was_thanks"] and not ctx["review_sent"]


def test_190_model_context(question, manager):
    sent = answer(question, manager, "The synthetic item is available.")
    echo(question)
    with SessionLocal() as db:
        snap = context_snapshot(db, db.get(Conversation, question.conversation_id), CFG)
    for history in (context(question)["previous"], snap["messages"]):
        assert [m["text"] for m in history if m["role"] == "out"] == [sent.body]
    with (
        SessionLocal() as db,
        patch("app.api.ai.rate_limit"),
        patch("app.api.ai.get_setting", return_value=uid()),
        patch("app.api.ai.settings", return_value=CFG),
        patch("app.api.ai.OpenAIAdapter.billed"),
        patch("app.api.ai.summarize", new_callable=AsyncMock) as summary,
    ):
        conversation_summary(question.conversation_id, SummaryInput(language="en"), manager, db)
        history = str(summary.await_args.args[-1])
        assert sent.body in history and AWAY not in history


def test_191_repeat_backfill():
    channel, body = uid(), "Synthetic away " + uid()
    start = now() - timedelta(days=60)
    with SessionLocal.begin() as db:
        rows = []
        for i, text in enumerate([body, body, body, WEEKEND]):
            chat = Conversation(channel_id=channel, chat_id=uid(), chat_type="whatsapp")
            db.add(chat)
            db.flush()
            row = Message(
                conversation_id=chat.id, channel_id=channel, external_id=uid(), body=text,
                direction="out", author_type=PHONE, status="sent",
                created_at=start + timedelta(days=i),
            )
            db.add(row)
            rows.append(row)
    for _ in range(2):
        with SessionLocal.begin() as db:
            backfill(db)
        with SessionLocal() as db:
            assert [db.get(Message, m.id).author_type for m in rows] == [PHONE, PHONE, PHONE, AUTO]


def test_192_erp_reply_after_auto(question, manager):
    draft = pending(question)
    echo(question)
    sent = answer(question, manager, "This is a manual response.")
    assert sent.reply_acknowledged
    with SessionLocal() as db:
        old = db.get(AIDraft, draft.id)
        chat = db.get(Conversation, question.conversation_id)
        assert (old.decision, old.reason) == ("superseded", "manual_reply")
        assert (chat.state, chat.unread_count) == ("waiting_customer", 0)


def test_192b_short_greetings_are_manual_replies():
    channel = uid()
    for _ in range(3):
        inbound = asyncio.run(receive(channel, uid(), QUESTION))
        draft = pending(inbound)
        assert echo(inbound, "Hello!").author_type == PHONE
        with SessionLocal() as db:
            old = db.get(AIDraft, draft.id)
            assert (old.decision, old.reason) == ("superseded", "manual_reply")


def test_192v_historical_repetition_is_only_counted():
    channel = uid()
    body = "The synthetic response was reused by a manager. " + uid()
    start = now() - timedelta(days=90)
    with SessionLocal.begin() as db:
        before = backfill(db, apply=False)
        for i in range(3):
            chat = Conversation(channel_id=channel, chat_id=uid(), chat_type="whatsapp")
            db.add(chat)
            db.flush()
            db.add(Message(
                conversation_id=chat.id, channel_id=channel, external_id=uid(), body=body,
                direction="out", author_type=PHONE, status="sent",
                created_at=start + timedelta(days=i),
            ))
        db.flush()
        after = backfill(db)
        assert after["repeated"] == before["repeated"] + 1
        assert after["unmarked"] == before["unmarked"] + 3
    with SessionLocal() as db:
        authors = db.scalars(select(Message.author_type).where(Message.channel_id == channel))
        assert authors.all() == [PHONE, PHONE, PHONE]
