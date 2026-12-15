"""Both live ingestion paths share the one-time language decision and explicit send target."""

import asyncio
import os
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import Conversation, Message, WebhookEvent, now, uid
from app.services.ai_config import AIConfig
from app.services.dialog_languages import text_language
from app.services.mail_dialogs import import_letter
from app.services.outbox import deliver_message
from app.services.sales_drafts import collect
from app.workers.worker import process_webhook
from tests import test_bilingual_dialogs as bilingual
from tests.site_acceptance import FORM, SPANISH
from tests.synthetic_mail import mailbox_id


@pytest.mark.parametrize(
    "body", ["", "97133-L1100", "X" * 14 + "123", "https://example.invalid/p/abc", "0" * 10]
)
def test_reference_does_not_determine_language(body):
    assert text_language(body) is None


@pytest.mark.skipif(os.getenv("CRM_INTEGRATION_TEST") != "1", reason="requires isolated PostgreSQL")
@pytest.mark.parametrize("channel", ["whatsapp", "email"])
@pytest.mark.parametrize(
    "first,language,words",
    [
        ("", "fr", "Bonjour, je cherche une pièce pour ma voiture."),
        ("Kia Sportage", "fr", "Bonjour, je cherche une pièce pour ma voiture."),
        (FORM, "es", SPANISH),
        (FORM, "es", FORM + "\n" + SPANISH),
        ("97133-L1100", "es", "Hola, necesito una pieza para mi coche."),
    ],
    ids=["photo_then_french", "ambiguous_then_french", "164_empty_then_spanish", "164_filled_spanish", "part_then_spanish"],
)
def test_first_live_text_and_send_override(channel, first, language, words):
    fixture = bilingual.BilingualAcceptance("runTest")
    fixture.setUp()
    account, address = uid(), mailbox_id()
    chat = address if channel == "email" else "fixture-" + uid()

    def incoming(body, photo=False):
        if channel == "email":
            letter = dict(
                at=int(now().timestamp() * 1000),
                outgoing=False,
                contacts=[{"email": address}],
                text=body,
                unread=True,
                provider_id=uid(),
                attachments=[{"type": "image/png"}] if photo else [],
            )
            with SessionLocal.begin() as db:
                import_letter(db, account, mailbox_id(), letter, True)
        else:
            with SessionLocal.begin() as db:
                event = WebhookEvent(
                    payload={
                        "messages": [
                            {
                                "channelId": account,
                                "chatId": chat,
                                "chatType": "whatsapp",
                                "messageId": uid(),
                                "status": "inbound",
                                "type": "image" if photo else "text",
                                "text": body,
                            }
                        ]
                    }
                )
                db.add(event)
                db.flush()
                eid = event.id
            asyncio.run(process_webhook({"redis": AsyncMock()}, eid))
        with SessionLocal() as db:
            c = db.scalar(
                select(Conversation).where(
                    Conversation.channel_id == account, Conversation.chat_id == chat
                )
            )
            assert c is not None
            return c.id, c.customer_id

    def send(text, source, target, expected, translate=True, reject=False):
        wire = AsyncMock(return_value=expected)
        api = "/api/conversations/" + cid + "/messages"
        with patch("app.services.translations.translate_text", wire):
            response = fixture.client.post(
                api,
                json={
                    "client_id": uid(),
                    "text": text,
                    "source_language": source,
                    "target_language": "client",
                },
            )
        if reject:
            assert (
                response.status_code == 422
                and response.json()["detail"]["code"] == "translation_values"
            )
            return
        assert response.status_code in (200, 201)
        if translate:
            wire.assert_awaited_once_with(text, source, target)
        else:
            wire.assert_not_awaited()
        mid = response.json()["id"]
        with SessionLocal() as db:
            row = db.get(Message, mid)
            assert row.delivery_target_language == target and row.delivery_body == expected
        wa = AsyncMock(return_value={"messageId": uid()})
        mail = AsyncMock(return_value={"messageId": uid()})
        with (
            patch("app.services.outbox.WazzupAdapter.send_message", wa),
            patch("app.services.mail_dialogs.deliver_mail", mail),
            patch("app.services.outbox.get_setting", return_value="test-transport"),
        ):
            asyncio.run(deliver_message({"redis": AsyncMock()}, mid))
        if channel == "whatsapp":
            assert wa.await_args.args[0]["text"] == expected
        else:
            assert mail.await_args.args[5] == expected

    try:
        cid, customer_id = incoming(first, photo=not first)
        profile = "/api/customers/" + customer_id

        def read():
            reply = fixture.client.get(profile)
            assert reply.status_code == 200
            return reply.json()

        card = read()
        assert (card["language"], card["language_source"], card["translate_outgoing"]) == (
            "en",
            "default",
            False,
        )
        with SessionLocal.begin() as db:
            db.get(Conversation, cid).ai_mode = "off"
        send("The price is 25 dollars.", "en", "en", "The price is 25 dollars.", translate=False)
        incoming(words)
        assert (read()["language"], read()["language_source"]) == (language, "detected")
        incoming("Thank you, please send me an update.")
        assert read()["language"] == language
        assert (
            fixture.client.patch(
                profile, json={"version": read()["version"], "translation_client_language": "de"}
            ).status_code
            == 200
        )
        incoming("Merci pour votre réponse.")
        card = read()
        assert (card["language"], card["language_source"], card["detected_language"]) == (
            "de",
            "manual",
            language,
        )
        with SessionLocal() as db:
            assert collect(db, db.get(Conversation, cid), AIConfig())["client_language"] == "de"
        send("Цена 25 долларов.", "ru", "de", "Der Preis beträgt 25 USD.")
        send("Der Preis beträgt 25 USD.", "ru", "de", "Der Preis beträgt 25 USD.", translate=False)
        send("Цена 25 долларов.", "ru", "de", "Der Preis beträgt 35 USD.", reject=True)
        assert (
            fixture.client.patch(
                profile, json={"version": read()["version"], "translation_client_language": "auto"}
            ).status_code
            == 200
        )
        assert (read()["language"], read()["language_source"]) == (language, "detected")
        incoming("Could you please let me know when the order is ready?")
        assert read()["language"] == language
        incoming("Please send the shipping details when they are available.")
        assert (read()["language"], read()["language_source"]) == ("en", "detected")
    finally:
        fixture.tearDown()
