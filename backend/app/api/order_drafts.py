"""Explicit decisions for order warnings, independent of the inbound AI pipeline."""

import asyncio
import uuid
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.auth import rate_limit
from app.api.inbox import (
    MessageInput,
    describe_message,
    enqueue,
    locked_conversation,
    translate_before_send,
    writer,
)
from app.core.db import get_db
from app.integrations.openai import AIError
from app.models import AuditEvent, Conversation, Customer, Message, OrderWarning, User, now
from app.services.dialog_languages import (
    Language,
    client_language,
    manager_language,
    outgoing_language,
    source_for_send,
)
from app.services.outbox import emit
from app.services.reply_templates import already_signed, has_unfilled, signed_template
from app.services.translation_values import EditCheck, changed, confirm_edits

router = APIRouter(prefix="/api", tags=["order-drafts"])
LIMIT = timedelta(days=14)


class SendInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    final_text: str | None = Field(None, min_length=1, max_length=10000)
    source_language: Language
    target_language: str = Field(pattern=r"^(?:original|client)$|^[a-z]{2,3}(?:-[A-Za-z]{2,4})?$")
    value_confirmation: str = Field("", max_length=64)


def _pending(row):
    return bool(
        row and row.decision == "pending" and row.body and row.expires_at
        and now() < min(row.created_at + LIMIT, row.expires_at)
    )


def _locked(db, draft_id):
    return db.scalar(
        select(OrderWarning)
        .where(OrderWarning.id == draft_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def _version(row, language):
    if language == "en":
        return row.body
    return row.basis.get("_translations", {}).get(language)


def _preview(db, draft_id, cid, language):
    """Reserve a translation briefly so polling tabs don't repeat the same lookup."""
    from app.services.translations import translate_text

    row = _locked(db, draft_id)
    if not _pending(row) or row.conversation_id != cid or _version(row, language):
        db.rollback()
        return
    versions = dict(row.basis.get("_translations", {}))
    retry = "retry_after:" + language
    if versions.get(retry, 0) > now().timestamp():
        db.rollback()
        return
    original = row.body
    versions[retry] = now().timestamp() + 120
    row.basis = {**row.basis, "_translations": versions}
    db.commit()
    try:
        value = asyncio.run(translate_text(original, "en", language))
    except AIError:
        return
    if not value or not value.strip() or changed(original, value) or has_unfilled(value):
        return
    row = _locked(db, draft_id)
    if _pending(row) and row.conversation_id == cid and row.body == original:
        versions = dict(row.basis.get("_translations", {}))
        versions.setdefault(language, value)
        versions.pop(retry, None)
        row.basis = {**row.basis, "_translations": versions}
        db.commit()
    else:
        db.rollback()


@router.get("/conversations/{conversation_id}/order-drafts")
def drafts(conversation_id: str, user=Depends(writer), db: Session = Depends(get_db)):
    chat = db.get(Conversation, conversation_id)
    if not chat:
        raise HTTPException(404, "Диалог не найден")
    if chat.chat_type != "whatsapp":
        return {"items": []}
    customer = db.get(Customer, chat.customer_id) if chat.customer_id else None
    language, client = manager_language(user), client_language(customer)
    timestamp = now()
    query = select(OrderWarning).where(
        OrderWarning.conversation_id == conversation_id,
        OrderWarning.decision == "pending",
        OrderWarning.expires_at > timestamp,
        OrderWarning.created_at > timestamp - LIMIT,
        OrderWarning.body != "",
    ).order_by(OrderWarning.created_at.desc(), OrderWarning.id)
    rows = db.scalars(query).all()
    missing = [
        (row.id, lang)
        for row in rows
        for lang in dict.fromkeys((language, client))
        if not _version(row, lang)
    ]
    if missing:
        for draft_id, lang in missing:
            _preview(db, draft_id, conversation_id, lang)
        rows = db.scalars(query.execution_options(populate_existing=True)).all()
    items = []
    for row in rows:
        if _pending(row):
            reading = _version(row, language)
            items.append({
                "id": row.id, "number": row.number,
                "basis": {k: v for k, v in row.basis.items() if k != "_translations"},
                "expires_at": min(row.created_at + LIMIT, row.expires_at),
                "text": reading or row.body, "language": language if reading else "en",
                "english_text": row.body, "client_language": client,
                "client_text": _version(row, client),
            })
    return {"items": items}


def _get(db, draft_id):
    row = db.get(OrderWarning, draft_id)
    if not row or not row.conversation_id or not row.body or row.decision in ("seen", "notice"):
        raise HTTPException(404, "Черновик по заказу не найден")
    return row


def _check(db, row, cid, actor, fingerprint=None):
    if not row or row.conversation_id != cid:
        raise HTTPException(409, "Чат заказа изменился. Обновите диалог")
    if row.decided_by == actor:
        if fingerprint is None and row.decision == "rejected":
            return {"ok": True}
        if (
            fingerprint is not None and row.decision in ("sent", "edited")
            and row.decision_input == fingerprint and row.message_id
        ):
            msg = db.get(Message, row.message_id)
            if msg and msg.conversation_id == cid and msg.author_id == actor:
                return describe_message(msg, db, actor)
    if not _pending(row):
        raise HTTPException(409, "Черновик уже обработан или истёк срок его действия")


def _finish(db, row, actor, decision):
    row.decision, row.decided_by, row.decided_at = decision, actor, now()
    db.add(AuditEvent(user_id=actor, target=row.id, action="order_draft." + decision))
    cid = row.conversation_id
    db.commit()
    emit("ai.changed", conversations=[cid])


@router.post("/order-drafts/{draft_id}/reject")
def reject(draft_id: str, user=Depends(writer), db: Session = Depends(get_db)):
    cid = _get(db, draft_id).conversation_id
    locked_conversation(db, cid)
    row = _locked(db, draft_id)
    replay = _check(db, row, cid, user.id)
    if replay:
        return replay
    _finish(db, row, user.id, "rejected")
    return {"ok": True}


@router.post("/order-drafts/{draft_id}/send")
def send(draft_id: str, body: SendInput, user=Depends(writer), db: Session = Depends(get_db)):
    row = _get(db, draft_id)
    cid, original, actor = row.conversation_id, row.body, user.id
    fingerprint = body.model_dump(exclude={"value_confirmation"})
    replay = _check(db, row, cid, actor, fingerprint)
    if replay:
        return replay
    chat = db.get(Conversation, cid)
    if not chat or chat.chat_type != "whatsapp":
        raise HTTPException(409, "Чат WhatsApp не найден")
    recipient = (chat.customer_id, chat.channel_id, chat.chat_id)
    customer = db.get(Customer, chat.customer_id) if chat.customer_id else None
    source = body.source_language
    target = outgoing_language(customer, source, body.target_language)
    reference = _version(row, source)
    if not reference:
        raise HTTPException(409, "Обновите черновик на языке чтения")
    text = reference if body.final_text is None else body.final_text
    if not text.strip() or has_unfilled(text):
        raise HTTPException(422, "Заполните текст и все метки шаблона перед отправкой")
    edited = text != reference
    if edited:
        source = source_for_send(text, source, target, body.target_language)
        confirm_edits(
            db, EditCheck(value_confirmation=body.value_confirmation), actor, cid,
            ["order", draft_id], text, reference,
            chat=chat, customer=customer, translated=source != target,
        )
    # An unchanged template is always translated from English, never via the reading copy.
    canonical, lang = (text, source) if edited else (original, "en")
    translated = None if edited else _version(row, target)
    rate_limit("translate-send:" + actor, 30, 60)
    db.rollback()
    if not translated:
        translated = asyncio.run(translate_before_send(canonical, lang, target))
    if not translated.strip() or changed(canonical, translated):
        raise HTTPException(
            422, {"code": "translation_values", "source": canonical, "translation": translated}
        )

    # Recheck the decision and recipient after translation, under the same lock as enqueue.
    chat = locked_conversation(db, cid)
    row = _locked(db, draft_id)
    replay = _check(db, row, cid, actor, fingerprint)
    if replay:
        return replay
    if (
        row.body != original or chat.chat_type != "whatsapp"
        or recipient != (chat.customer_id, chat.channel_id, chat.chat_id)
    ):
        raise HTTPException(409, "Черновик или получатель изменился. Обновите диалог")
    user = db.get(User, actor, populate_existing=True)
    if not user or not user.active:
        raise HTTPException(403, "Доступ закрыт")
    writer(user)
    if not edited:
        text = signed_template(text, user.name)
        translated = signed_template(translated, user.name)
    elif not already_signed(text, user.name):
        text = signed_template(text.rstrip(), user.name).rstrip()
        translated = signed_template(translated.rstrip(), user.name).rstrip()
    if max(len(text), len(translated)) > 10000:
        raise HTTPException(422, "Сократите сообщение до 10 000 символов вместе с подписью")
    message_id = uuid.uuid5(uuid.NAMESPACE_URL, "koravto/order-warning/" + draft_id)
    if db.get(Message, str(message_id)):
        raise HTTPException(409, "Идентификатор отправки уже используется")
    msg = enqueue(
        db, chat,
        MessageInput(client_id=message_id, text=text, source_language=source, target_language=target),
        user, prepared=(translated, source, target), exact_template=not edited, order_warning=True,
    )
    row.message_id, row.decision_input = msg.id, fingerprint
    _finish(db, row, actor, "edited" if edited else "sent")
    emit(conversations=[cid])
    return describe_message(msg, db, actor)
