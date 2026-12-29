import asyncio
import mimetypes
import re
import uuid
from collections import Counter
from datetime import timedelta, timezone
from typing import Literal
from urllib.parse import quote

import phonenumbers
from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from itsdangerous import BadSignature, SignatureExpired
from pydantic import BaseModel, Field
from sqlalchemy import Text, and_, cast, func, or_, select, text
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.auth import current_user, rate_limit
from app.core.db import get_db
from app.core.security import file_signer
from app.core.settings import get_setting
from app.integrations.channels.wazzup import IntegrationError, WazzupAdapter
from app.models import (
    AIDraft,
    Attachment,
    AuditEvent,
    Conversation,
    Customer,
    CustomerAvatar,
    CustomerIdentity,
    CustomerNumber,
    Message,
    MessageAction,
    MessageHidden,
    OrderWarning,
    Task,
    User,
    now,
)
from app.services.ai import supersede
from app.services.customer_orders import recalculate
from app.services.customers import (
    attach_conversation,
    latest_profile_note,
    matching_numbers,
    parse_customer_number,
    structure_lock,
)
from app.services.delivery import customer_delivery
from app.services.dialog_languages import (
    client_language,
    incoming_enabled,
    manager_language,
    outgoing_language,
    source_for_send,
)
from app.services.mail_dialogs import channel_links, connected_channel
from app.services.message_content import rich_content
from app.services.onec_customers import connection_settings, customer_snapshot, refresh_customer
from app.services.outbox import emit, error_text
from app.services.reply_templates import has_unfilled
from app.services.storage import MAX_FILE_SIZE, read_file, save_file
from app.services.translation_values import EditCheck, changed, confirm_edits
from app.services.wazzup_stub import NOTICE, PREFIX, display, is_stub

router = APIRouter(prefix="/api", tags=["inbox"])


def writer(user=Depends(current_user)):
    if user.role not in ("admin", "manager"):
        raise HTTPException(403, "Отправка сообщений доступна менеджерам и администраторам")
    return user


def locked_conversation(db, conversation_id):
    row = db.scalar(
        select(Conversation).where(Conversation.id == conversation_id).with_for_update()
    )
    if not row:
        raise HTTPException(404, "Диалог не найден")
    return row


def pending_draft():
    ordinary = (
        select(AIDraft.id)
        .where(
            AIDraft.conversation_id == Conversation.id,
            AIDraft.decision == "pending",
            AIDraft.state.in_(("ready", "escalated")),
            AIDraft.body != "",
        )
        .exists()
    )
    timestamp = now()
    order = select(OrderWarning.id).where(
        OrderWarning.conversation_id == Conversation.id,
        Conversation.chat_type == "whatsapp",
        OrderWarning.decision == "pending",
        OrderWarning.expires_at > timestamp,
        OrderWarning.created_at > timestamp - timedelta(days=14),
        OrderWarning.body != "",
    ).exists()
    return or_(ordinary, order)


def last_activity():
    return (
        select(func.max(Message.timeline_at))
        .where(
            Message.conversation_id == Conversation.id,
            Message.is_private_note.is_(False),
            Message.author_type != "system",
        )
        .correlate(Conversation)
        .scalar_subquery()
    )


def customer_cards(db, customer_ids):
    number = (
        select(func.min(CustomerNumber.number))
        .where(CustomerNumber.customer_id == Customer.id)
        .correlate(Customer)
        .scalar_subquery()
    )
    rows = db.execute(
        select(Customer, number, CustomerAvatar.updated_at)
        .outerjoin(CustomerAvatar, CustomerAvatar.customer_id == Customer.id)
        .where(Customer.id.in_(customer_ids))
    )
    return {p.id: (p, f"C-{n:05d}" if n else None, photo_at) for p, n, photo_at in rows}


def visible_to_user(user_id):
    return ~(
        select(MessageHidden.message_id)
        .where(MessageHidden.message_id == Message.id, MessageHidden.user_id == user_id)
        .exists()
    )


def describe_conversation(c, db, user_id=None, *, cards=None, onec_settings=None, links=None):
    onec_settings = onec_settings or connection_settings(db)
    onec = customer_snapshot(c, db, settings=onec_settings)
    if links is None:
        links = channel_links(db, [c], onec_settings[1])
    customer_name = onec["clients"][0]["name"] if len(onec["clients"]) == 1 else ""
    if cards is None:
        cards = customer_cards(db, [c.customer_id]) if c.customer_id else {}
    profile, client_number, photo_at = cards.get(c.customer_id, (None, None, None))
    if profile and profile.name_manual:
        customer_name = profile.name
    last = db.scalar(
        select(Message)
        .where(
            Message.conversation_id == c.id,
            Message.is_private_note.is_(False),
            Message.author_type != "system",
            visible_to_user(user_id),
        )
        .order_by(Message.timeline_at.desc(), Message.id.desc())
        .limit(1)
    )
    return {
        "avatar_url": f"/api/customers/{c.customer_id}/avatar?v={int(photo_at.timestamp())}"
        if photo_at
        else None,
        "phone_country": onec["phone_country"] or (profile.country if profile else ""),
        "linked_dialogs": sorted(links.get(c.id, []), key=lambda row: (row["label"], row["id"])),
        "is_onec_customer": bool(onec["clients"] or onec["candidates"]) or (
            c.chat_type == "email" and bool(db.scalar(select(CustomerIdentity.id).where(
                CustomerIdentity.type == "email", CustomerIdentity.value == c.chat_id, CustomerIdentity.verified)))
        ),
        "email": c.chat_id if c.chat_type == "email" else None,
        "id": c.id,
        "name": c.name,
        "display_name": customer_name or (profile.name if profile else "") or c.name or c.phone,
        "customer_id": c.customer_id,
        "order_count": profile.order_count
        if profile
        and profile.order_count is not None
        and profile.order_config == onec_settings[1]
        and onec["status"] != "not_configured"
        else None,
        "customer_type": profile.customer_type if profile else "retail",
        "client_number": client_number,
        "onec_status": onec["status"],
        "onec_stale": onec["stale"],
        "phone": c.phone,
        "chat_type": c.chat_type,
        "channel_id": c.channel_id,
        "state": c.state,
        "updated_at": last.timeline_at if last else c.created_at,
        "inbound_seq": c.inbound_seq,
        "translation": {
            "translate_incoming": incoming_enabled(
                profile, manager_language(db.get(User, user_id) if user_id else None)
            ),
            "incoming_translation_auto": profile.incoming_translation_auto,
            "translate_outgoing": profile.translate_outgoing,
            "translation_client_language": client_language(profile),
            "client_language_mode": profile.translation_client_language,
            "translation_manager_language": manager_language(
                db.get(User, user_id) if user_id else None
            ),
        }
        if profile
        else None,
        "assignee_id": c.assignee_id,
        "needs_human": c.needs_human,
        "human_reason": c.human_reason,
        "ai_mode": c.ai_mode,
        "order_numbers": c.order_numbers,
        "unread_count": c.unread_count,
        "task_updated": c.task_updated,
        "has_ai_draft": bool(
            db.scalar(
                select(pending_draft()).select_from(Conversation).where(Conversation.id == c.id)
            )
        ),
        "last_message": ("Сообщение удалено" if last.deleted else display(last)[:120]) if last else "",
        "last_status": last.status if last else "",
        "last_has_attachment": bool(last and last.attachment_id and not last.deleted),
    }


def describe_message(m, db, user_id=None):
    from app.services.translations import languages, translation_row, view_translation

    conversation = db.get(Conversation, m.conversation_id)
    profile = (
        db.get(Customer, conversation.customer_id)
        if conversation and conversation.customer_id
        else None
    )
    pair = languages(m, profile)
    translated = translation_row(db, m, pair)
    reading = view_translation(db, m, profile, db.get(User, user_id)) if user_id else None
    action = db.scalar(
        select(MessageAction)
        .where(MessageAction.message_id == m.id)
        .order_by(MessageAction.created_at.desc())
        .limit(1)
    )
    quoted = db.get(Message, m.quoted_message_id) if m.quoted_message_id else None
    quote_hidden = bool(
        quoted and (quoted.deleted or (user_id and db.get(MessageHidden, (user_id, quoted.id))))
    )
    author = db.get(User, m.author_id) if m.author_id else None
    history = [entry for entry in (m.history or []) if isinstance(entry, dict)]
    archive_author = next(
        (
            entry["source_author_name"].strip()[:200]
            for entry in reversed(history)
            if entry.get("source") == "wazzup_archive"
            and isinstance(entry.get("source_author_name"), str)
            and entry["source_author_name"].strip()
        ),
        None,
    )

    attachment = db.get(Attachment, m.attachment_id) if m.attachment_id else None
    task = db.get(Task, m.task_id) if m.task_id else None
    return {
        "id": m.id,
        "direction": m.direction,
        "author_type": m.author_type,
        "author_name": author.name if author else archive_author,
        "text": "" if m.deleted else display(m),
        "wazzup_stub": is_stub(m),
        "version": m.version,
        "author_id": m.author_id,
        "task_id": m.task_id,
        "task_number": task.number if task else None,
        "external": not m.external_id.startswith("local:"),
        "sent_at": m.sent_at,
        "action": {
            "id": action.id,
            "kind": action.kind,
            "state": action.state,
            "error": error_text(action.error),
        }
        if action
        else None,
        "translation": {
            "state": translated.state if translated else "pending",
            "text": translated.body if translated and translated.state == "ready" else None,
            "error": translated.error if translated else None,
            "source": pair[0],
            "target": pair[1],
        }
        if pair
        else None,
        "mail": m.mail_meta if not m.is_private_note else None,
        "reading_translation": reading,
        "delivery_language": m.delivery_target_language,
        "source_language": m.delivery_source_language,
        "delivery_text": m.delivery_body if not m.deleted else None,
        "kind": m.kind,
        "status": "" if m.status == "archived" else m.status,
        "edited": m.edited,
        "history": []
        if m.deleted or is_stub(m)
        else [entry for entry in history if isinstance(entry.get("body"), str)],
        "content": rich_content(m.kind, "" if m.deleted else display(m)),
        "deleted": m.deleted,
        # The inbox merges pages by this ISO string. Use one offset and fixed precision.
        "created_at": m.timeline_at.astimezone(timezone.utc).isoformat(timespec="microseconds"),
        "is_private_note": m.is_private_note,
        "error_code": m.error_code,
        "error_text": error_text(m.error_code),
        "quoted_message_id": m.quoted_message_id,
        "quoted_text": "Сообщение удалено" if quote_hidden else (
            NOTICE if (m.quoted_text or "").startswith(PREFIX) else m.quoted_text
        ),
        "attachment_name": attachment.filename if attachment else None,
        "attachment_mime": attachment.mime if attachment else None,
        "attachment_url": "/api/files/" + file_signer().dumps(m.attachment_id)
        if attachment and not m.deleted
        else None,
    }


def medium_filter(db, medium):
    if medium == "email":
        return and_(Conversation.chat_type == "email", Conversation.channel_id == connected_channel(db))
    return Conversation.chat_type != "email"


def client_filter(query, group, db):
    if group in ("partners", "retail", "cart"):
        return query.where(
            Conversation.customer_id.in_(
                select(Customer.id).where(Customer.customer_type == ("partner" if group == "partners" else group))
            )
        )
    if group == "regular":
        values, fingerprint = connection_settings(db)
        return (
            query.where(
                Conversation.customer_id.in_(
                    select(Customer.id).where(
                        Customer.order_count >= 2, Customer.order_config == fingerprint
                    )
                )
            )
            if all(values)
            else query.where(False)
        )
    return query


def conversation_listing(
    user=Depends(current_user),
    db: Session = Depends(get_db),
    q: str = Query("", max_length=200),
    state: str = "",
    assignee: str = "",
    channel: str = "",
    medium: Literal["chat", "email"] = "chat",
    needs_human: bool = False,
    ai_draft: bool = False,
    group: Literal["all", "regular", "partners", "retail", "cart"] = "all",
    sort: Literal["newest", "oldest"] = "newest",
):
    query = client_filter(select(Conversation), group, db).where(medium_filter(db, medium))
    if ai_draft:
        query = query.where(pending_draft())
    if state:
        query = query.where(Conversation.state == state)
    if assignee:
        query = query.where(Conversation.assignee_id == (user.id if assignee == "me" else assignee))
    if channel:
        query = query.where(Conversation.channel_id == channel)
    if needs_human:
        query = query.where(Conversation.needs_human.is_(True))
    number = parse_customer_number(q)
    if number is not None:
        partial_ids = query.with_only_columns(Conversation.id).where(
            Conversation.customer_id.in_(matching_numbers(q))
        ).correlate(None)
        # Explicit customer numbers also locate closed or filtered-out conversations.
        query = select(Conversation).where(medium_filter(db, medium), or_(
            Conversation.customer_id.in_(select(CustomerNumber.customer_id).where(CustomerNumber.number == number)),
            Conversation.id.in_(partial_ids),
        ))
    elif q.strip():
        q = q.strip()
        fulltext = select(Message.conversation_id).where(
            or_(func.to_tsvector(text("'simple'"), Message.body).op("@@")(
                func.plainto_tsquery(text("'simple'"), q)
            ), Message.mail_meta["subject"].astext.icontains(q, autoescape=True))
        )
        conditions = [
            Conversation.customer_id.in_(matching_numbers(q)),
            Conversation.chat_id.icontains(q, autoescape=True),
            Conversation.customer_id.in_(
                select(Customer.id).where(Customer.name.icontains(q, autoescape=True))
            ),
            Conversation.name.icontains(q, autoescape=True),
            Conversation.order_numbers.op("@>")([q]),
            Conversation.id.in_(fulltext),
        ]
        values, fingerprint = connection_settings(db)
        if all(values):
            conditions.append(
                and_(
                    Conversation.onec_config == fingerprint,
                    or_(
                        (Conversation.chat_type == "email") & (Conversation.onec_phone == Conversation.chat_id),
                        (Conversation.chat_type != "email") & (Conversation.onec_phone == func.regexp_replace(Conversation.phone, "[^0-9]", "", "g")),
                    ),
                    cast(Conversation.onec_clients, Text).icontains(q, autoescape=True),
                )
            )
        # A phone fragment may contain formatting, but never letters or an email address.
        digits = re.sub(r"[\s().-]", "", q).removeprefix("+")
        if digits.isascii() and digits.isdigit():
            conditions.append(Conversation.phone.contains(digits))
            conditions.append(
                Conversation.customer_id.in_(
                    select(CustomerIdentity.customer_id).where(
                        CustomerIdentity.type == "phone", CustomerIdentity.value.contains(digits)
                    )
                )
            )
        query = query.where(or_(*conditions))
    activity = func.coalesce(last_activity(), Conversation.created_at)
    if state == "waiting_us":
        first_unanswered = (
            select(func.min(Message.created_at))
            .where(
                Message.conversation_id == Conversation.id,
                Message.direction == "in",
                Message.inbound_seq > Conversation.answered_seq,
                Message.deleted.is_(False),
                Message.is_private_note.is_(False),
                Message.author_type != "system",
            )
            .correlate(Conversation)
            .scalar_subquery()
        )
        activity = func.coalesce(first_unanswered, activity)
    return query, (activity.asc() if sort == "oldest" else activity.desc(), Conversation.id)


@router.get("/conversations/{conversation_id}/position")
def conversation_position(conversation_id: str, listing=Depends(conversation_listing), db: Session = Depends(get_db)):
    query, order = listing
    ranked = query.with_only_columns(
        Conversation.id, func.row_number().over(order_by=order).label("row_number")
    ).subquery()
    position = db.scalar(select(ranked.c.row_number - 1).where(ranked.c.id == conversation_id))
    return {"position": position}


@router.get("/conversations")
def conversations(
    offset: int = Query(0, ge=0),
    listing=Depends(conversation_listing),
    user=Depends(current_user),
    db: Session = Depends(get_db),
):
    query, order = listing
    dialogs = db.scalars(query.order_by(*order).offset(offset).limit(50)).all()
    cards = customer_cards(db, {c.customer_id for c in dialogs if c.customer_id})
    settings = connection_settings(db)
    links = channel_links(db, dialogs, settings[1])
    return [
        describe_conversation(c, db, user.id, cards=cards, onec_settings=settings, links=links) for c in dialogs
    ]


@router.get("/conversations/counts")
def counts(
    medium: Literal["chat", "email"] = "chat",
    user=Depends(current_user),
    db: Session = Depends(get_db),
    group: Literal["all", "regular", "partners", "retail", "cart"] = "all",
):
    query = select(
        func.count().label("all"),
        func.count().filter(Conversation.unread_count > 0).label("unanswered"),
        func.count().filter(Conversation.state == "waiting_us").label("waiting_us"),
        func.count().filter(Conversation.assignee_id == user.id).label("mine"),
        func.count().filter(Conversation.needs_human).label("human"),
        func.count().filter(Conversation.state == "closed").label("closed"),
        func.count().filter(pending_draft()).label("ai_draft"),
        select(func.count())
        .select_from(Task)
        .where(Task.assignee_id == user.id, Task.completed_at.is_(None))
        .scalar_subquery()
        .label("open_tasks"),
    ).select_from(Conversation)
    return dict(db.execute(client_filter(query, group, db).where(medium_filter(db, medium))).mappings().one())


@router.get("/conversations/{conversation_id}")
def conversation_detail(
    conversation_id: str, user=Depends(current_user), db: Session = Depends(get_db)
):
    row = db.get(Conversation, conversation_id)
    if not row:
        raise HTTPException(404, "Диалог не найден")
    result = describe_conversation(row, db, user.id)
    note = latest_profile_note(db, row.customer_id) if row.customer_id else None
    result["note_preview"] = note.body[:200] if note else ""
    return result


@router.get("/conversations/{conversation_id}/customer")
async def customer_from_onec(conversation_id: str, user=Depends(current_user)):
    result = await refresh_customer(conversation_id)
    if result is None:
        raise HTTPException(404, "Диалог не найден")
    return await run_in_threadpool(customer_delivery, result)


@router.post("/conversations/{conversation_id}/customer/refresh")
async def refresh_customer_from_onec(conversation_id: str, user=Depends(writer)):
    result = await refresh_customer(conversation_id, force=True)
    if result is None:
        raise HTTPException(404, "Диалог не найден")
    return await run_in_threadpool(customer_delivery, result)


@router.get("/conversations/{conversation_id}/images")
def conversation_images(
    conversation_id: str, user=Depends(current_user), db: Session = Depends(get_db)
):
    rows = db.execute(
        select(Message.id, Attachment.id, Attachment.filename, Message.timeline_at)
        .join(Attachment, Message.attachment_id == Attachment.id)
        .where(
            Message.conversation_id == conversation_id,
            visible_to_user(user.id),
            Message.deleted.is_(False),
            Attachment.mime.startswith("image/"),
            Attachment.mime != "image/svg+xml",
        )
        .order_by(Message.timeline_at, Message.id)
    )
    signer = file_signer()
    gallery = [(at, {"id": mid, "name": name, "url": "/api/files/" + signer.dumps(aid)})
               for mid, aid, name, at in rows]
    for mid, meta, at in db.execute(select(Message.id, Message.mail_meta, Message.timeline_at).where(
            Message.conversation_id == conversation_id, visible_to_user(user.id), ~Message.deleted,
            Message.mail_meta["provider_id"].astext.is_not(None), Message.attachment_id.is_(None))):
        for i, filename in enumerate(meta.get("attachments") or []):
            mime = (meta.get("image_mime_types") or {}).get(str(i)) or mimetypes.guess_type(filename)[0]
            if mime in ("image/jpeg", "image/png", "image/gif", "image/webp", "image/bmp", "image/avif", "image/x-icon", "image/vnd.microsoft.icon"):
                gallery.append((at, {"id": f"{mid}:{i}", "name": filename,
                                     "url": f"/api/mail/messages/{mid}/attachments/{i}"}))
    return [item for _, item in sorted(gallery, key=lambda row: (row[0], row[1]["id"]))]


@router.get("/conversations/{conversation_id}/messages")
def messages(
    conversation_id: str,
    offset: int = Query(0, ge=0),
    before: str | None = None,
    ids: str = Query("", max_length=4000),
    user=Depends(current_user),
    db: Session = Depends(get_db),
):
    query = select(Message).where(
        Message.conversation_id == conversation_id,
        visible_to_user(user.id),
    )
    if ids:
        keys = ids.split(",")
        if len(keys) > 100:
            raise HTTPException(400, "Не более 100 сообщений")
        rows = db.scalars(
            query.where(Message.id.in_(keys)).order_by(Message.timeline_at, Message.id)
        ).all()
        result = [describe_message(m, db, user.id) for m in rows]
        db.commit()
        return result
    if before:
        cursor = db.get(Message, before)
        if not cursor or cursor.conversation_id != conversation_id:
            raise HTTPException(400, "Некорректный курсор")
        query = query.where(
            or_(
                Message.timeline_at < cursor.timeline_at,
                (Message.timeline_at == cursor.timeline_at) & (Message.id < cursor.id),
            )
        )
    rows = db.scalars(
        query.order_by(Message.timeline_at.desc(), Message.id.desc()).offset(offset).limit(50)
    ).all()
    result = [describe_message(m, db, user.id) for m in reversed(rows)]
    db.commit()
    return result


class MessageInput(EditCheck):
    client_id: uuid.UUID
    text: str = Field("", max_length=10000)
    attachment_id: str | None = None
    quoted_message_id: str | None = None
    is_private_note: bool = False
    source_language: str | None = Field(None, pattern=r"^[a-z]{2,3}(?:-[A-Za-z]{2,4})?$")
    target_language: str | None = Field(None, pattern=r"^(?:original|client)$|^[a-z]{2,3}(?:-[A-Za-z]{2,4})?$")


class NewConversation(MessageInput):
    phone: str = Field(min_length=5, max_length=100)
    country: str = Field("RU", min_length=2, max_length=2)
    channel_id: str = Field("", max_length=100)
    name: str = Field("", max_length=200)


def enqueue(db, conversation, body, user, *, prepared=None, new_subject=None, exact_template=False,
            order_warning=False):
    mail = conversation.chat_type == "email"
    message_id = str(body.client_id)
    # A stable client UUID makes HTTP retries idempotent even after losing the response.
    existing = db.get(Message, message_id)
    if existing:
        if existing.conversation_id != conversation.id or existing.author_id != user.id:
            raise HTTPException(409, "Идентификатор отправки уже используется")
        original_text = existing.body
        if existing.attachment_id and not existing.is_private_note and not mail:
            caption = db.get(Message, str(uuid.uuid5(body.client_id, "caption")))
            original_text = caption.body if caption else ""
        if (
            original_text != body.text
            or (not body.is_private_note and existing.client_choice_source != (
                (body.source_language or "") if body.target_language == "client" else None
            ))
            or (new_subject is not None and (existing.mail_meta or {}).get("subject") != new_subject)
            or existing.attachment_id != body.attachment_id
            or existing.quoted_message_id != body.quoted_message_id
            or existing.is_private_note != body.is_private_note
            or (
                body.source_language
                and not body.is_private_note
                and body.target_language != "client"
                and existing.delivery_source_language != body.source_language
            )
            or (
                body.target_language
                and not body.is_private_note
                and body.target_language != "client"
                and existing.delivery_target_language
                != (
                    body.source_language
                    if body.target_language == "original"
                    else body.target_language
                )
            )
        ):
            raise HTTPException(
                409, "Содержание отправки изменилось. Обновите диалог перед повтором."
            )
        return existing
    if not body.is_private_note and prepared and changed(body.text, prepared[0]):
        raise HTTPException(422, {"code":"translation_values", "source":body.text, "translation":prepared[0]})
    if not body.is_private_note and has_unfilled(body.text, prepared[0] if prepared else None, new_subject, user.mail_signature if mail else None):
        raise HTTPException(422, "Заполните все метки шаблона перед отправкой")
    # Prepared sends (including drafts) already ran this check before translation.
    if not body.is_private_note and prepared is None:
        profile = db.get(Customer, conversation.customer_id) if conversation.customer_id else None
        translated = bool(profile and profile.translate_outgoing
                          and profile.translation_manager_language != client_language(profile))
        # Creation can be rolled back on a 409. Bind confirmation to the stable
        # destination and request UUID instead of a transient conversation UUID.
        scope_id = [conversation.channel_id, conversation.chat_id] if (
            new_subject is not None or isinstance(body, NewConversation)
        ) else conversation.id
        confirm_edits(db, body, user.id, scope_id, message_id, body.text, chat=conversation,
                      customer=profile, translated=translated)
    if not body.text.strip() and not body.attachment_id:
        raise HTTPException(400, "Введите текст или выберите файл")
    attachment = db.get(Attachment, body.attachment_id) if body.attachment_id else None
    if body.attachment_id and (not attachment or attachment.uploaded_by != user.id):
        raise HTTPException(400, "Файл не найден среди ваших загрузок")
    quoted = db.get(Message, body.quoted_message_id) if body.quoted_message_id else None
    if body.quoted_message_id and (
        not quoted
        or quoted.conversation_id != conversation.id
        or quoted.is_private_note
        or is_stub(quoted)
        or quoted.deleted
        or quoted.external_id.startswith("local:")
        or quoted.author_type == "system"
    ):
        raise HTTPException(400, "Нельзя процитировать это сообщение")
    timestamp = now()
    msg = Message(
        id=message_id,
        client_choice_source=(body.source_language or "") if body.target_language == "client" and not body.is_private_note else None,
        conversation_id=conversation.id,
        channel_id=conversation.channel_id,
        external_id="local:" + message_id,
        direction="out",
        author_type="user",
        author_id=user.id,
        body=body.text if mail or not attachment or body.is_private_note else "",
        attachment_id=body.attachment_id,
        kind="document" if attachment else "text",
        status="note" if body.is_private_note else "queued",
        is_private_note=body.is_private_note,
        quoted_message_id=body.quoted_message_id,
        quoted_text=(quoted.delivery_body if quoted.delivery_body is not None else quoted.body)[
            :1000
        ]
        if quoted
        else "",
        created_at=timestamp,
        # A separate order notice never acknowledges a pending customer question.
        reply_through_seq=0 if order_warning else conversation.inbound_seq,
        next_attempt_at=None if body.is_private_note else timestamp,
    )

    if mail and new_subject is not None:
        msg.mail_meta = {"subject": new_subject, "new_message": True}
    elif mail and not body.is_private_note:
        parent = quoted or db.scalar(select(Message).where(
            Message.conversation_id == conversation.id, ~Message.is_private_note,
            Message.mail_meta.is_not(None), Message.direction.in_(("in", "out"))
        ).order_by(Message.timeline_at.desc(), Message.id.desc()).limit(1))
        metadata = (parent.mail_meta or {}) if parent else {}
        msg.mail_meta = {k: metadata.get(k) for k in ("subject", "thread_id", "references", "rfc_id", "reply_to")}

    if mail and not body.is_private_note:
        msg.mail_meta = {**msg.mail_meta, "signature": user.mail_signature or ""}
        if exact_template:
            msg.mail_meta["exact_template"] = True

    def prepare(message):
        if prepared is None:
            from app.services.translations import prepare_outgoing

            prepare_outgoing(db, conversation, message)
        else:
            translated, source, target = prepared
            message.delivery_source_language, message.delivery_target_language = source, target
            message.delivery_body = translated if message.body else ""

    if not body.is_private_note:
        prepare(msg)
        if not order_warning:
            supersede(db, conversation.id, "manual_reply")
    db.add(msg)
    if attachment and body.text.strip() and not body.is_private_note and not mail:
        caption_id = str(uuid.uuid5(body.client_id, "caption"))
        caption = Message(
            id=caption_id,
            conversation_id=conversation.id,
            channel_id=conversation.channel_id,
            external_id="local:" + caption_id,
            direction="out",
            author_type="user",
            author_id=user.id,
            body=body.text,
            status="queued",
            created_at=timestamp + timedelta(microseconds=1),
            next_attempt_at=timestamp,
            reply_through_seq=conversation.inbound_seq,
        )
        prepare(caption)
        db.add(caption)
    if not body.is_private_note:
        conversation.updated_at = timestamp
        if conversation.state == "closed":
            conversation.state = "waiting_customer"
    db.add(
        AuditEvent(
            user_id=user.id,
            action="message.note" if body.is_private_note else "message.queued",
            target=message_id,
        )
    )
    db.flush()
    return msg


async def translate_before_send(value, source, target):
    from app.integrations.openai import AIError
    from app.services.translations import translate_text

    if not value.strip() or source == target:
        return value
    try:
        return await translate_text(value, source, target)
    except AIError:
        raise HTTPException(
            502,
            "Не удалось перевести сообщение. Оно не отправлено; текст сохранён. Повторите попытку или выберите отправку без перевода.",
        ) from None


@router.post("/conversations/{conversation_id}/messages", status_code=201)
async def send(
    conversation_id: str, body: MessageInput, user=Depends(writer), db: Session = Depends(get_db)
):
    return await run_in_threadpool(lambda: asyncio.run(_send(conversation_id, body, user, db)))


async def _send(conversation_id, body, user, db):
    prepared = None
    if (body.source_language or body.target_language == "client") and not body.is_private_note:
        conversation = db.get(Conversation, conversation_id)
        if not conversation:
            raise HTTPException(404, "Диалог не найден")
        if db.get(Message, str(body.client_id)):
            msg = enqueue(db, locked_conversation(db, conversation_id), body, user)
            return describe_message(msg, db, user.id)
        profile = db.get(Customer, conversation.customer_id) if conversation.customer_id else None
        source = body.source_language or manager_language(user)
        target = outgoing_language(profile, source, body.target_language)
        source = source_for_send(body.text, source, target, body.target_language)
        if has_unfilled(body.text):
            raise HTTPException(422, "Заполните все метки шаблона перед отправкой")
        confirm_edits(db, body, user.id, conversation_id, str(body.client_id), body.text,
                      chat=conversation, customer=profile, translated=source != target)
        rate_limit("translate-send:" + user.id, 30, 60)
        # No conversation/DB lock is held while waiting for the translator.
        db.rollback()
        translated = await translate_before_send(body.text, source, target)
        prepared = (translated, source, target)
    conversation = locked_conversation(db, conversation_id)
    msg = enqueue(db, conversation, body, user, prepared=prepared)
    db.commit()
    emit(conversations=[conversation.id])
    return describe_message(msg, db, user.id)


@router.post("/conversations", status_code=201)
async def new_conversation(
    body: NewConversation, user=Depends(writer), db: Session = Depends(get_db)
):
    return await run_in_threadpool(lambda: asyncio.run(_new_conversation(body, user, db)))


async def _new_conversation(body, user, db):
    try:
        parsed = phonenumbers.parse(body.phone, body.country.upper())
        if not phonenumbers.is_valid_number(parsed):
            raise ValueError()
        phone = phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
    except (phonenumbers.NumberParseException, ValueError):
        raise HTTPException(400, "Укажите действительный телефон с кодом страны") from None
    existing_message = db.get(Message, str(body.client_id))
    if existing_message:
        c = db.get(Conversation, existing_message.conversation_id)
        if existing_message.author_id != user.id or not c or c.phone != phone:
            raise HTTPException(409, "Идентификатор отправки уже используется")
        enqueue(db, c, body, user)
        return describe_conversation(c, db, user.id)
    channel_id = body.channel_id or get_setting(db, "wazzup.default_channel_id", "")
    channel_key = get_setting(db, "wazzup.api_key", "")
    db.rollback()
    try:
        channels = await WazzupAdapter(channel_key).list_channels()
    except IntegrationError as error:
        raise HTTPException(502, "Не удалось проверить каналы Wazzup: " + error.code) from None
    choices = [c for c in channels if c["transport"] == "whatsapp"]
    if not channel_id and len(choices) == 1:
        channel_id = choices[0]["channelId"]
    selected = next((c for c in choices if c["channelId"] == channel_id), None)
    if not selected or selected["state"] != "active":
        raise HTTPException(400, "Выберите активный канал WhatsApp")
    structure_lock(db)
    # Serialize first-contact accounting across all managers and channels.
    db.execute(text("SELECT pg_advisory_xact_lock(734010)"))
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": channel_id + ":" + phone[1:]},
    )
    conversation = db.scalar(
        select(Conversation)
        .where(Conversation.channel_id == channel_id, Conversation.chat_id == phone[1:])
        .with_for_update()
    )
    if not conversation:
        count = db.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(
                AuditEvent.action == "conversation.first",
                AuditEvent.created_at >= now() - timedelta(hours=1),
            )
        )
        if count >= get_setting(db, "inbox.first_messages_per_hour", 20):
            raise HTTPException(429, "Достигнут лимит первых сообщений новым номерам за час")
        conversation = Conversation(
            channel_id=channel_id,
            chat_id=phone[1:],
            phone=phone,
            name=body.name.strip(),
            assignee_id=user.id,
        )
        db.add(conversation)
        db.flush()
        db.add(AuditEvent(user_id=user.id, action="conversation.first", target=conversation.id))
    attach_conversation(db, conversation)
    enqueue(db, conversation, body, user)
    db.commit()
    emit(conversations=[conversation.id])
    return describe_conversation(conversation, db, user.id)


class NewMailDialog(BaseModel):
    value_confirmation: str = Field("", max_length=64)
    client_id: uuid.UUID
    email: str = Field(max_length=254, pattern=r"^[^\s@<>,;]+@[^\s@<>,;]+\.[^\s@<>,;]+$")
    subject: str = Field(min_length=1, max_length=250, pattern=r"^[^\r\n]+$")
    text: str = Field(min_length=1, max_length=10000)


@router.post("/mail/conversations", status_code=201)
def new_mail_conversation(body: NewMailDialog, user=Depends(writer), db: Session = Depends(get_db)):
    from app.services.mail_dialogs import contact_dialog
    channel = connected_channel(db)
    if not channel:
        raise HTTPException(409, "Сначала подключите почтовый ящик")
    if not body.subject.strip():
        raise HTTPException(400, "Введите тему письма")
    email = body.email.casefold()
    structure_lock(db)
    conversation = contact_dialog(db, channel, {"email": email}, now())
    enqueue(db, conversation, MessageInput(client_id=body.client_id, text=body.text,
                                           value_confirmation=body.value_confirmation),
            user, new_subject=body.subject.strip())
    db.commit()
    emit(conversations=[conversation.id])
    return describe_conversation(conversation, db, user.id)


class ConversationPatch(BaseModel):
    assignee_id: str | None = None
    state: Literal["waiting_us", "waiting_customer", "closed"] | None = None
    needs_human: bool | None = None
    ai_mode: Literal["default", "draft", "off"] | None = None
    name: str | None = Field(None, max_length=200)
    order_numbers: list[str] | None = Field(None, max_length=50)


@router.patch("/conversations/{conversation_id}")
def change_conversation(
    conversation_id: str,
    body: ConversationPatch,
    user=Depends(writer),
    db: Session = Depends(get_db),
):
    if body.assignee_id:
        structure_lock(db)
    c = locked_conversation(db, conversation_id)
    values = body.model_dump(exclude_unset=True)
    if values.get("assignee_id"):
        assignee = db.get(User, values["assignee_id"], with_for_update={"read": True}, populate_existing=True)
        if not assignee or not assignee.active or assignee.role not in ("manager", "admin"):
            raise HTTPException(400, "Выберите действующего менеджера")
    if any(v is None and k != "assignee_id" for k, v in values.items()):
        raise HTTPException(400, "Пустое значение недопустимо")
    if body.order_numbers is not None:
        if any(not item.strip() or len(item) > 100 for item in body.order_numbers):
            raise HTTPException(400, "Некорректный номер заказа")
        values["order_numbers"] = list(dict.fromkeys(item.strip() for item in body.order_numbers))
    if values.get("needs_human") is False:
        c.human_reason = ""
    for key, value in values.items():
        setattr(c, key, value)
    db.add(AuditEvent(user_id=user.id, action="conversation.updated", target=c.id))
    if body.order_numbers is not None:
        recalculate(db, c.customer_id)
    db.commit()
    emit(conversations=[c.id])
    return describe_conversation(c, db, user.id)


@router.post("/conversations/{conversation_id}/read")
def mark_read(conversation_id: str, user=Depends(current_user), db: Session = Depends(get_db)):
    c = locked_conversation(db, conversation_id)
    c.task_updated = False
    db.commit()
    return {"ok": True}


class ResponseStateInput(BaseModel):
    required: bool
    inbound_seq: int = Field(ge=0)


@router.post("/conversations/{conversation_id}/response-state")
def response_state(
    conversation_id: str,
    body: ResponseStateInput,
    user=Depends(writer),
    db: Session = Depends(get_db),
):
    from app.services.response_state import refresh_unanswered

    c = locked_conversation(db, conversation_id)
    if c.inbound_seq != body.inbound_seq:
        raise HTTPException(
            409, "Пришло новое сообщение. Обновите диалог перед изменением отметки."
        )
    if c.chat_type == "email":
        from app.services.mail_jobs import queue_read_state
        last_mail = db.scalar(select(Message).where(
            Message.conversation_id == c.id, Message.direction == "in", ~Message.deleted,
            ~Message.is_private_note, Message.mail_meta["provider_id"].astext.is_not(None)
        ).order_by(Message.timeline_at.desc(), Message.id.desc()).limit(1))
        if not last_mail:
            raise HTTPException(400, "В диалоге нет входящих писем")
        if connected_channel(db) != c.channel_id:
            raise HTTPException(409, "Почтовый ящик изменился")
        if last_mail.inbound_seq is None:
            c.inbound_seq += 1
            last_mail.inbound_seq = c.inbound_seq
        latest = last_mail.inbound_seq
        queue_read_state(db, c.channel_id, last_mail.mail_meta["provider_id"], body.required)
    else:
        if not c.inbound_seq:
            raise HTTPException(400, "В диалоге ещё нет сообщения клиента")
        latest = db.scalar(
            select(Message.inbound_seq)
            .where(
                Message.conversation_id == c.id,
                Message.direction == "in",
                Message.inbound_seq.is_not(None),
                Message.deleted.is_(False),
            )
            .order_by(Message.inbound_seq.desc())
            .limit(1)
        )
        if latest is None:
            raise HTTPException(400, "В диалоге нет доступных сообщений клиента")
    c.answered_seq = latest - 1 if body.required else c.inbound_seq
    refresh_unanswered(db, c)
    if not body.required:
        supersede(db, c.id, "no_reply_required")
    db.add(
        AuditEvent(
            user_id=user.id,
            action="conversation.requires_reply"
            if body.required
            else "conversation.no_reply_required",
            target=c.id,
        )
    )
    db.commit()
    emit(conversations=[c.id])
    return describe_conversation(c, db, user.id)


class RetryInput(BaseModel):
    confirm_duplicate_risk: bool = False


@router.post("/messages/{message_id}/retry")
def retry(message_id: str, body: RetryInput, user=Depends(writer), db: Session = Depends(get_db)):
    msg = db.scalar(select(Message).where(Message.id == message_id).with_for_update())
    if (
        not msg
        or msg.author_type not in ("user", "ai")
        or msg.is_private_note
        or msg.status not in ("error", "uncertain")
    ):
        raise HTTPException(409, "Это сообщение нельзя отправить повторно")
    if msg.status == "uncertain" and not body.confirm_duplicate_risk:
        raise HTTPException(
            409, "Сначала проверьте переписку: сообщение могло дойти. Повтор может создать дубль."
        )
    if msg.send_started_at and now() - msg.send_started_at < timedelta(seconds=65):
        raise HTTPException(409, "Подождите минуту после предыдущей попытки")
    if msg.error_code == "unfilled_template" or has_unfilled(msg.body, msg.delivery_body):
        raise HTTPException(422, "Заполните все метки шаблона и отправьте исправленный текст")
    msg.status, msg.error_code = "queued", None
    msg.send_started_at, msg.send_attempts, msg.next_attempt_at = None, 0, now()
    db.add(AuditEvent(user_id=user.id, action="message.retry_confirmed", target=msg.id))
    db.commit()
    emit(conversations=[msg.conversation_id])
    return describe_message(msg, db)


@router.get("/channels")
async def channels(user=Depends(current_user), db: Session = Depends(get_db)):
    try:
        client = await run_in_threadpool(channels_adapter, db)
        return await client.list_channels()
    except IntegrationError as e:
        raise HTTPException(502, "Wazzup: " + e.code) from None


def channels_adapter(db: Session):
    key = get_setting(db, "wazzup.api_key", "")
    db.commit()  # Release the DB slot before waiting on the external provider.
    return WazzupAdapter(key)


@router.get("/team")
def team(user=Depends(current_user), db: Session = Depends(get_db)):
    members = db.scalars(select(User).where(User.active).order_by(User.email)).all()
    names = Counter(member.name.casefold() for member in members)
    return [
        {
            "id": u.id,
            "name": u.name,
            "role": u.role,
            "label": f"{u.name} ({u.email})" if names[u.name.casefold()] > 1 else u.name,
        }
        for u in members
    ]


@router.post("/uploads", status_code=201)
def upload(file: UploadFile = File(), user=Depends(writer), db: Session = Depends(get_db)):
    content = file.file.read(MAX_FILE_SIZE + 1)
    if not content or len(content) > MAX_FILE_SIZE:
        raise HTTPException(400, "Файл должен быть непустым и не больше 10 МБ")
    filename = (file.filename or "attachment").replace("\\", "/").split("/")[-1][:200]
    mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    key, backend = save_file(content)
    item = Attachment(
        storage_key=key,
        backend=backend,
        filename=filename,
        size=len(content),
        uploaded_by=user.id,
        mime=mime,
    )
    db.add(item)
    db.commit()
    return {"id": item.id, "filename": filename, "size": len(content)}


@router.get("/files/{signature}")
def download_file(signature: str, db: Session = Depends(get_db), preview: int | None = Query(None, ge=1, le=640)):
    try:
        attachment_id = file_signer().loads(signature, max_age=600)
    except (BadSignature, SignatureExpired):
        raise HTTPException(404, "Ссылка недействительна") from None
    return attachment_response(db, attachment_id, preview)


def attachment_response(db: Session, attachment_id: str, preview: int | None):
    item = db.get(Attachment, attachment_id)
    if not item:
        raise HTTPException(404, "Файл не найден")
    key, backend, mime, filename = item.storage_key, item.backend, item.mime, item.filename
    db.rollback()
    content = read_file(key, backend)
    if preview:
        from app.services.mail_images import thumbnail
        return thumbnail(content, preview)
    inline = mime in {
        "image/jpeg",
        "image/png",
        "image/webp",
        "image/gif",
        "audio/mpeg",
        "audio/ogg",
        "audio/wav",
        "audio/mp4",
        "video/mp4",
        "video/webm",
    }
    return Response(
        content,
        media_type=mime if inline else "application/octet-stream",
        headers={
            "Content-Disposition": ("inline" if inline else "attachment")
            + "; filename*=UTF-8''"
            + quote(filename),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )
