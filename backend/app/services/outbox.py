"""Database outbox. Unknown delivery is never blindly retried after Wazzup's 60s window."""

import asyncio
import contextlib
import json
import random
from datetime import timedelta

from sqlalchemy import select, text, update

from app.services.reply_templates import has_unfilled
from app.core.config import config
from app.core.db import SessionLocal
from app.core.security import file_signer
from app.core.settings import get_setting, redis_client
from app.integrations.channels.wazzup import IntegrationError, WazzupAdapter
from app.models import Conversation, DeliveryReceipt, Message, now, uid

ERRORS = {
    "translation_values": "Перевод изменил значения. Проверьте оба текста.",
    "unfilled_template": "Заполните все метки шаблона перед отправкой.",
    "gmail_auth": "Проверьте подключение Gmail и право отправки.",
    "gmail_rejected": "Gmail отклонил отправку письма.",
    "gmail_unknown": "Ответ Gmail не получен. Проверьте папку «Отправленные» перед повтором.",
    "gmail_unavailable": "Не удалось подключиться к Gmail.",

    "change_unknown": "Результат изменения не подтверждён. Проверьте сообщение в WhatsApp перед повтором.",
    "message_changed": "Сообщение уже изменилось. Обновите диалог.",
    "MESSAGES_EDITING_TIME_EXPIRED": "Истёк срок редактирования сообщения.",
    "MESSAGES_DELETION_TIME_EXPIRED": "Истёк срок удаления сообщения.",
    "CHANNEL_INVALID_TRANSPORT_FOR_EDITING": "Этот канал не поддерживает редактирование.",
    "CHANNEL_INVALID_TRANSPORT_FOR_DELETION": "Этот канал не поддерживает удаление.",
    "MESSAGES_NOT_FOUND": "Провайдер не нашёл сообщение.",
    "translation_not_configured": "Для перевода не настроен ключ OpenAI.",
    "BAD_CONTACT": "Номер не зарегистрирован в WhatsApp или недоступен.",
    "MESSAGES_NOT_TEXT_FIRST": "Тариф Wazzup не позволяет писать этому номеру первым.",
    "MESSAGES_IS_SPAM": "Wazzup отклонил сообщение как спам.",
    "SPAM": "Wazzup отклонил сообщение как спам.",
    "CHANNEL_NOT_FOUND": "Канал WhatsApp не найден.",
    "CHANNEL_BLOCKED": "Канал WhatsApp заблокирован.",
    "CHANNEL_UNAVAILABLE": "Канал WhatsApp недоступен. Проверьте подключение телефона.",
    "TOO_MANY_EXT_REQS": "Слишком много отправок. Попробуйте позже.",
    "key_not_configured": "Ключ Wazzup не настроен.",
    "delivery_unknown": "Результат отправки не подтверждён. Проверьте переписку в WhatsApp перед повтором.",
    "REPEATED_CRM_MESSAGE_ID": "Wazzup уже принял это сообщение. Ожидается подтверждение доставки.",
}


def error_text(code):
    return ERRORS.get(code, "Ошибка отправки: " + str(code)) if code else None


def emit(event="messages.changed", **payload):
    # A failed live notification must not roll back a committed message.
    with contextlib.suppress(Exception):
        redis_client.publish("crm:events", json.dumps({"type": event, **payload}))


def status_forward(old, new):
    ranks = {
        "queued": 0,
        "sending": 0,
        "retry": 0,
        "uncertain": 0,
        "accepted": 1,
        "sent": 2,
        "delivered": 3,
        "read": 4,
    }
    if old in ("delivered", "read") and new == "error":
        return old
    if old in ranks and new in ranks and ranks[new] < ranks[old]:
        return old
    return new if new in {*ranks, "inbound", "error", "note"} else old


async def deliver_message(ctx, message_id):
    token = uid()
    channel_key = None
    try:
        with SessionLocal() as db:
            msg = db.get(Message, message_id)
            if not msg or msg.status not in ("queued", "retry") or msg.is_private_note:
                return
            channel_key = "crm:outbound:lock:" + msg.channel_id
        if not await ctx["redis"].set(channel_key, token, nx=True, ex=120):
            return
        with SessionLocal() as db:
            initial = db.get(Message, message_id)
            if not initial:
                return
            db.scalar(
                select(Conversation)
                .where(Conversation.id == initial.conversation_id)
                .with_for_update()
            )
            msg = db.scalar(
                select(Message)
                .where(Message.id == message_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if not msg or msg.status not in ("queued", "retry"):
                return
            from app.services.translation_values import changed
            if msg.delivery_body is not None and changed(msg.body,msg.delivery_body):
                msg.status,msg.error_code,msg.next_attempt_at="error","translation_values",None
                db.commit()
                emit(conversations=[msg.conversation_id])
                return
            if has_unfilled(msg.body, msg.delivery_body):
                msg.status, msg.error_code, msg.next_attempt_at = "error", "unfilled_template", None
                db.commit()
                emit(conversations=[msg.conversation_id])
                return
            if msg.author_type == "ai" and not msg.send_started_at:
                from app.models import AIDraft
                from app.services.ai import auto_allowed

                draft = db.scalar(select(AIDraft).where(AIDraft.message_id == msg.id))
                conversation = db.get(Conversation, msg.conversation_id)
                if not draft or not auto_allowed(db, draft, conversation):
                    msg.status, msg.next_attempt_at, msg.error_code = (
                        "cancelled",
                        None,
                        "ai_superseded",
                    )
                    if draft:
                        draft.decision, draft.reason = "superseded", "policy_or_message_changed"
                    db.commit()
                    emit(conversations=[msg.conversation_id])
                    return
            if msg.next_attempt_at and msg.next_attempt_at > now():
                return
            # Preserve order in a conversation (file, then caption) and on a channel.
            earlier = db.scalar(
                select(Message.id)
                .where(
                    Message.channel_id == msg.channel_id,
                    Message.status.in_(["queued", "retry", "sending", "translating"]),
                    Message.created_at < msg.created_at,
                )
                .limit(1)
            )
            if earlier:
                return
            if msg.send_started_at and (now() - msg.send_started_at).total_seconds() >= 50:
                msg.status, msg.error_code = "uncertain", "delivery_unknown"
                msg.next_attempt_at = None
                db.commit()
                emit(conversations=[msg.conversation_id])
                return
            conversation = db.get(Conversation, msg.conversation_id)
            if not conversation:
                return
            mail = conversation.chat_type == "email"
            key = get_setting(db, "gmail.credentials" if mail else "wazzup.api_key", "")
            parent = msg.mail_meta or {}
            if mail and "signature" not in parent and msg.author_id:
                from app.models import User
                author = db.get(User, msg.author_id)
                parent = {**parent, "signature": author.mail_signature if author else ""}
                msg.mail_meta = parent
            file_info = None
            if mail and msg.attachment_id:
                from app.models import Attachment
                attached = db.get(Attachment, msg.attachment_id)
                file_info = attached.filename, attached.mime, attached.storage_key, attached.backend
            delivery_body = msg.delivery_body if msg.delivery_body is not None else msg.body
            payload = {
                "channelId": msg.channel_id,
                "chatId": conversation.chat_id,
                "chatType": conversation.chat_type,
                "crmMessageId": msg.id,
            }
            if msg.attachment_id:
                payload["contentUri"] = (
                    config().public_url + "/api/files/" + file_signer().dumps(msg.attachment_id)
                )
            else:
                payload["text"] = msg.delivery_body if msg.delivery_body is not None else msg.body
            if msg.quoted_message_id:
                quoted = db.get(Message, msg.quoted_message_id)
                if quoted and not quoted.external_id.startswith("local:"):
                    payload["refMessageId"] = quoted.external_id
            msg.status = "sending"
            msg.send_started_at = msg.send_started_at or now()
            msg.send_attempts += 1
            msg.next_attempt_at = now() + timedelta(seconds=90)
            db.commit()
            conversation_id = msg.conversation_id
        try:
            if mail:
                from app.services.mail_dialogs import deliver_mail
                result = await deliver_mail(key, payload["channelId"], payload["chatId"], message_id,
                                            parent, delivery_body, file_info)
            else:
                result = await WazzupAdapter(key).send_message(payload)
            failure = None
        except IntegrationError as error:
            result, failure = None, error
        with SessionLocal() as db:
            db.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": payload["channelId"] + ":" + payload["chatId"]},
            )
            # Match inbox/AI lock order when a reply or cancellation arrives during delivery.
            conversation = db.scalar(
                select(Conversation).where(Conversation.id == conversation_id).with_for_update()
            )
            msg = db.scalar(select(Message).where(Message.id == message_id).with_for_update())
            if not msg:
                return
            if mail and msg.status == "sent" and msg.external_id.startswith("mail:"):
                return  # The Gmail Sent copy arrived while the submit call was finishing.
            if result:
                external_id = result["messageId"]
                echo = db.scalar(
                    select(Message)
                    .where(
                        Message.channel_id == msg.channel_id,
                        Message.external_id == external_id,
                        Message.id != msg.id,
                    )
                    .with_for_update()
                )
                if echo:
                    msg.provider_at = echo.provider_at
                    msg.status = status_forward("sent", echo.status)
                    db.execute(
                        update(Message)
                        .where(Message.quoted_message_id == echo.id)
                        .values(quoted_message_id=msg.id)
                    )
                    db.delete(echo)
                    db.flush()
                else:
                    msg.status = status_forward(msg.status, "sent")
                receipt = db.get(DeliveryReceipt, external_id)
                if receipt:
                    msg.status = status_forward(msg.status, receipt.status)
                msg.external_id = external_id
                msg.sent_at = now()
                if mail:
                    from app.integrations.mail_delivery import rfc_message_id
                    msg.mail_meta = {**parent, "rfc_id": rfc_message_id(msg.id),
                                     "references": " ".join(filter(None, [parent.get("references"), parent.get("rfc_id")])),
                                     "recipient": parent.get("reply_to") or payload["chatId"],
                                     "reply_to": None}
                msg.error_code = receipt.error_code if receipt and msg.status == "error" else None
                msg.next_attempt_at = None
                if conversation and conversation.updated_at <= msg.created_at:
                    conversation.state = "waiting_customer"
            elif failure:
                code = failure.code
                if code == "REPEATED_CRM_MESSAGE_ID":
                    msg.status, msg.error_code = "accepted", code
                    msg.sent_at, msg.next_attempt_at = now(), None
                elif mail and failure.ambiguous:
                    msg.status, msg.error_code, msg.next_attempt_at = "uncertain", "gmail_unknown", None
                elif failure.ambiguous:
                    elapsed = (now() - (msg.send_started_at or now())).total_seconds()
                    delay = [2, 8, 30][min(msg.send_attempts - 1, 2)]
                    if msg.send_attempts < 4 and elapsed + delay + 5 < 55:
                        msg.status, msg.error_code = "retry", code
                        msg.next_attempt_at = now() + timedelta(seconds=delay)
                    else:
                        msg.status, msg.error_code, msg.next_attempt_at = (
                            "uncertain",
                            "delivery_unknown",
                            None,
                        )
                else:
                    msg.status, msg.error_code, msg.next_attempt_at = "error", code, None
            if conversation:
                from app.services.response_state import acknowledge_reply

                acknowledge_reply(db, conversation, msg)
            db.commit()
        emit(conversations=[conversation_id])
    finally:
        if channel_key:
            # Token comparison means an expired lock cannot release a later sender's lock.
            await asyncio.sleep(1 + random.random() * 0.3)
            with contextlib.suppress(Exception):
                await ctx["redis"].eval(
                    "if redis.call('GET',KEYS[1]) == ARGV[1] then return redis.call('DEL',KEYS[1]) end return 0",
                    1,
                    channel_key,
                    token,
                )
