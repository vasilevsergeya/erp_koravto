import asyncio
import os
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import AIDraft, Conversation, Message, WebhookEvent, now, uid
from app.services.ai import process_draft
from app.services.ai_config import AIConfig
from app.services.mail_dialogs import import_letter
from app.workers.worker import process_webhook
from tests.synthetic_mail import mailbox_id


@pytest.mark.skipif(os.getenv("CRM_INTEGRATION_TEST") != "1", reason="requires isolated PostgreSQL")
@pytest.mark.parametrize("channel", ["whatsapp", "email"])
def test_late_inbound_during_generation(channel):
    channel_id = uid()
    chat = mailbox_id() if channel == "email" else "album-" + uid()
    start = now().replace(microsecond=0)
    caption = "Please check part 97133L1100"
    messages = [uid() for _ in range(3)]

    async def receive(n):
        at = start + timedelta(milliseconds=n)
        body = caption if n == 1 else ""
        if channel == "email":
            letter = dict(
                at=int(at.timestamp() * 1000),
                outgoing=False,
                contacts=[{"email": chat}],
                text=body,
                unread=True,
                provider_id=messages[n - 1],
                attachments=[],
            )
            with SessionLocal.begin() as db:
                import_letter(db, channel_id, mailbox_id(), letter, live=True)
        else:
            with SessionLocal.begin() as db:
                event = WebhookEvent(
                    payload={
                        "messages": [
                            {
                                "messageId": messages[n - 1],
                                "channelId": channel_id,
                                "chatId": chat,
                                "chatType": channel,
                                "type": "image",
                                "text": body,
                                "status": "inbound",
                                "dateTime": at.isoformat(),
                            }
                        ]
                    }
                )
                db.add(event)
                db.flush()
                event_id = event.id
            await process_webhook({"redis": AsyncMock()}, event_id)

    def pending():
        with SessionLocal() as db:
            return db.scalars(
                select(AIDraft)
                .join(Conversation)
                .where(Conversation.channel_id == channel_id, AIDraft.decision == "pending")
            ).one()

    async def run():
        await receive(1)
        await receive(3)
        interrupted = pending()
        snapshots = []

        async def assemble(adapter, cfg, context, **kwargs):
            snapshots.append(context)
            if len(snapshots) == 1:
                assert pending().state == "generating"
                await receive(2)
            return dict(
                text=f"Draft from {len(context['block'])} messages.",
                language="en",
                kind="template",
                reason="",
            )

        with (
            patch("app.services.ai.settings", return_value=AIConfig(enabled=True, auto_prepare_email=True)),
            patch("app.services.ai.get_setting", return_value=uid()),
            patch("app.services.sales_drafts.assemble", side_effect=assemble),
        ):
            await process_draft({}, interrupted.id)
            replacement = pending()
            assert replacement.state == "queued"
            assert replacement.inbound_id == interrupted.inbound_id
            assert replacement.generation > interrupted.generation
            await receive(2)  # Provider retry of the same event.
            assert pending().id == replacement.id
            await process_draft({}, interrupted.id)
            await process_draft({}, replacement.id)

        ready = pending()
        assert (ready.id, ready.state, ready.body) == (
            replacement.id,
            "ready",
            "Draft from 3 messages.",
        )
        with SessionLocal() as db:
            rows = db.scalars(
                select(Message)
                .where(Message.channel_id == channel_id)
                .order_by(Message.created_at, Message.id)
            ).all()
            assert len(rows) == 3 and all(m.direction == "in" for m in rows)
            assert ready.inbound_id == rows[2].id
            assert [[m["id"] for m in ctx["block"]] for ctx in snapshots] == [
                [rows[0].id, rows[2].id],
                [m.id for m in rows],
            ]
            assert [m["text"] for m in snapshots[1]["block"]] == [caption, "", ""]
            assert snapshots[1]["features"]["parts"] == ["97133L1100"]
            if channel == "whatsapp":
                assert all(m["kind"] == "image" for m in snapshots[1]["block"])
            stale = db.get(AIDraft, interrupted.id)
            assert (stale.decision, stale.reason, stale.body) == ("superseded", "new_message", "")

    with patch("app.services.ai.settings", return_value=AIConfig(auto_prepare_email=True)):
        asyncio.run(run())
