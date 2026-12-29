import asyncio
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.auth import admin_user, current_user, rate_limit
from app.api.inbox import (
    MessageInput,
    describe_message,
    enqueue,
    locked_conversation,
    translate_before_send,
    writer,
)
from app.core.db import get_db
from app.core.settings import get_setting, invalidate_settings, put_setting
from app.integrations.openai import AIError, OpenAIAdapter
from app.models import (
    AIDraft,
    AIPrompt,
    AIUsage,
    ApprovedExample,
    AuditEvent,
    Conversation,
    Customer,
    Message,
    MessageHidden,
    User,
    now,
)
from app.services.ai import (
    current,
    enqueue_draft,
    latest_inbound,
    month_spend,
)
from app.services.ai_config import BASE_PROMPT, AIConfig, config_version, settings
from app.services.dialog_languages import (
    Language,
    client_language,
    manager_language,
    source_for_send,
)
from app.services.dialog_summary import message_batches, summarize
from app.services.outbox import emit
from app.services.reply_templates import already_signed, has_unfilled, signed_template
from app.services.translation_values import EditCheck, changed, confirm_edits
from app.services.wazzup_stub import is_stub
from app.services.whatsapp_auto import AUTO

router = APIRouter(prefix="/api", tags=["ai"])


def describe(d, reading_language=None):
    result = {
        k: getattr(d, k)
        for k in [
            "id",
            "conversation_id",
            "inbound_id",
            "generation",
            "state",
            "decision",
            "intent",
            "language",
            "body",
            "final_text",
            "reason",
            "rejection_category",
            "mode",
            "policy",
            "created_at",
            "decided_at",
            "auto_at",
            "prompt_id",
        ]
    }

    basis=(d.policy or {}).get("basis",{})
    result["client_language"] = (d.policy or {}).get("client_language") or d.language
    if (d.policy or {}).get("kind") == "template":
        client = result["client_language"]
        result["client_text"] = d.body if d.language == client else (d.manager_versions or {}).get(client)
    if basis:
        from datetime import datetime
        stamps=[datetime.fromisoformat(f["checked_at"]) for f in basis["facts"] if f["source"] in ("Mobis","Renault","Каталог")]
        result["catalog_stale"]=bool(stamps and (now()-min(stamps)).total_seconds()>3600*basis["catalog_ttl_hours"])
    language = reading_language or d.manager_language
    result.update(
        manager_language=language,
        manager_text=d.body if language == d.language else (d.manager_versions or {}).get(language),
        final_manager_text=d.final_manager_text,
        final_language=d.final_language,
    )
    return result


async def reading_version(db, draft_id, language, *, for_send=False):
    row = db.scalar(select(AIDraft).where(AIDraft.id == draft_id).with_for_update())
    if not row or not row.body or row.decision != "pending":
        return
    if language == row.language:
        return row.body
    if (row.manager_versions or {}).get(language):
        return row.manager_versions[language]
    retry_key = "retry_after:" + language
    if (row.manager_versions or {}).get(retry_key, 0) > now().timestamp():
        return
    source, original = row.language or "auto", row.body
    row.manager_versions = {**(row.manager_versions or {}), retry_key: now().timestamp() + 120}
    db.commit()
    from app.services.translations import translate_text

    mismatch = None
    try:
        value = await translate_text(original, source, language)
        from app.services.translation_values import changed

        if changed(original, value):
            mismatch, value = value, None
    except AIError:
        value = None
    row = db.scalar(
        select(AIDraft)
        .where(AIDraft.id == draft_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row and row.body == original:
        versions = dict(row.manager_versions or {})
        if value:
            versions[language] = value
            versions.pop(retry_key, None)
        else:
            versions[retry_key] = now().timestamp() + 60
        row.manager_versions = versions
        db.commit()
        if for_send and mismatch is not None:
            raise HTTPException(
                422, {"code": "translation_values", "source": original, "translation": mismatch}
            )
        return value


@router.get("/ai/settings")
def read_config(user=Depends(admin_user), db: Session = Depends(get_db)):
    cfg = settings(db)
    return {
        "config": cfg.model_dump(),
        "version": config_version(cfg),
        "configured": bool(get_setting(db, "openai.api_key", "")),
        "month_cost": month_spend(db, cfg),
        "orders_source": "customer_names_and_numbers_only",
    }


class ConfigInput(BaseModel):
    config: AIConfig
    version: str


@router.put("/ai/settings")
def save_config(body: ConfigInput, user=Depends(admin_user), db: Session = Depends(get_db)):
    db.execute(text("SELECT pg_advisory_xact_lock(734020)"))
    if body.version != config_version(settings(db)):
        raise HTTPException(409, "Настройки изменились. Обновите страницу")
    if body.config.duty_user_id:
        manager = db.get(User, body.config.duty_user_id)
        if not manager or not manager.active or manager.role not in ("manager", "admin"):
            raise HTTPException(400, "Выберите действующего менеджера")
    if settings(db).order_warnings_enabled != body.config.order_warnings_enabled:
        from app.services.order_warnings import reset_baseline
        reset_baseline(db)
    put_setting(db, "ai.config", body.config.model_dump(), False, user.id)
    db.commit()
    invalidate_settings()
    return read_config(user, db)


@router.post("/ai/check")
async def check_ai(user=Depends(admin_user), db: Session = Depends(get_db)):
    rate_limit("ai-check:" + user.id, 5, 60)
    cfg = settings(db)
    key = get_setting(db, "openai.api_key", "")
    db.rollback()
    if not key:
        raise HTTPException(400, "Сначала сохраните ключ OpenAI")
    adapter = OpenAIAdapter.billed(key, role="check")
    try:
        # Small synthetic capability checks; no customer data is sent by this action.
        schema = {
            "type": "object",
            "properties": {"ok": {"type": "boolean"}},
            "required": ["ok"],
            "additionalProperties": False,
        }
        for model in dict.fromkeys([cfg.model, cfg.classifier]):
            await adapter.response(
                model,
                'Return {"ok":true}.',
                [{"role": "user", "content": "Connection test"}],
                schema,
            )
        await adapter.embedding(cfg.embedding_model, "Connection test")
    except AIError as e:
        raise HTTPException(502, "OpenAI: " + str(e)) from None
    return {"ok": True}


@router.get("/ai/prompts")
def prompts(user=Depends(admin_user), db: Session = Depends(get_db)):
    rows = db.scalars(select(AIPrompt).order_by(AIPrompt.created_at.desc()).limit(100)).all()
    return {
        "base": BASE_PROMPT,
        "items": [
            {"id": p.id, "body": p.body, "active": p.active, "created_at": p.created_at}
            for p in rows
        ],
    }


class PromptInput(BaseModel):
    body: str = Field(min_length=1, max_length=16000)


@router.post("/ai/prompts", status_code=201)
def add_prompt(body: PromptInput, user=Depends(admin_user), db: Session = Depends(get_db)):
    db.execute(text("SELECT pg_advisory_xact_lock(734020)"))
    row = AIPrompt(body=body.body, created_by=user.id, active=False)
    db.add(row)
    db.flush()
    db.add(AuditEvent(user_id=user.id, action="ai.prompt.created", target=row.id))
    db.commit()
    return prompts(user, db)


@router.post("/ai/prompts/{prompt_id}/activate")
def activate(prompt_id: str, user=Depends(admin_user), db: Session = Depends(get_db)):
    db.execute(text("SELECT pg_advisory_xact_lock(734020)"))
    row = db.get(AIPrompt, prompt_id)
    if not row:
        raise HTTPException(404, "Версия не найдена")
    db.execute(update(AIPrompt).values(active=False))
    db.flush()
    row.active = True
    db.add(AuditEvent(user_id=user.id, action="ai.prompt.activated", target=row.id))
    db.commit()
    return prompts(user, db)


class SummaryInput(BaseModel):
    language: Language


@router.get("/me/summary-language")
def summary_language(user=Depends(writer)):
    return {"language": user.summary_language}


@router.put("/me/summary-language")
def save_summary_language(
    body: SummaryInput, user=Depends(writer), db: Session = Depends(get_db)
):
    user.summary_language = body.language
    db.commit()
    return {"language": body.language}


@router.post("/conversations/{conversation_id}/summary")
def conversation_summary(
    conversation_id: str, body: SummaryInput, user=Depends(writer), db: Session = Depends(get_db)
):
    rate_limit("ai-summary:" + user.id, 10, 60)
    conversation = db.get(Conversation, conversation_id)
    if not conversation:
        raise HTTPException(404, "Диалог не найден")
    cfg = settings(db)
    if not cfg.enabled or conversation.ai_mode == "off":
        raise HTTPException(409, "AI выключен")
    key = get_setting(db, "openai.api_key", "")
    if not key:
        raise HTTPException(409, "Ключ OpenAI не настроен")

    activity = Message.timeline_at
    rows = db.execute(
        select(
            activity.label("at"),
            Message.direction,
            Message.kind,
            Message.status,
            func.coalesce(Message.delivery_body, Message.body).label("text"),
        )
        .where(
            Message.conversation_id == conversation_id,
            ~Message.deleted,
            ~Message.is_private_note,
            Message.author_type.notin_(("system", AUTO)),
            ~select(MessageHidden.message_id)
            .where(MessageHidden.message_id == Message.id, MessageHidden.user_id == user.id)
            .exists(),
        )
        .order_by(activity, Message.id)
    )
    batches = list(message_batches(rows))
    db.rollback()  # Release the database connection while waiting for the provider.
    if not batches:
        raise HTTPException(400, "В диалоге пока нет сообщений для сводки")
    adapter = OpenAIAdapter.billed(key, role="summary")
    try:
        return asyncio.run(summarize(adapter, cfg.summary_model, body.language, batches))
    except AIError:
        raise HTTPException(502, "AI не смог подготовить сводку. Попробуйте ещё раз.") from None


@router.get("/conversations/{conversation_id}/draft")
async def draft(conversation_id: str, user=Depends(current_user), db: Session = Depends(get_db)):
    # Sync SQLAlchemy may wait for a pool slot; never block the HTTP event loop.
    return await run_in_threadpool(lambda: asyncio.run(_draft(conversation_id, user, db)))


async def _draft(conversation_id, user, db):
    if not db.get(Conversation, conversation_id):
        raise HTTPException(404, "Диалог не найден")
    row = db.scalar(
        select(AIDraft)
        .where(AIDraft.conversation_id == conversation_id)
        .order_by(
            (AIDraft.decision == "pending").desc(), AIDraft.created_at.desc(), AIDraft.id.desc()
        )
        .limit(1)
    )
    from app.services.sales_script import general_approved

    if row:
        await reading_version(db, row.id, manager_language(user))
    cfg = settings(db)
    return {
        "item": describe(row, manager_language(user)) if row else None,
        "script_approved": general_approved(db),
        "configured": bool(get_setting(db, "openai.api_key", "")),
        "enabled": cfg.enabled,
    }


@router.post("/conversations/{conversation_id}/draft/regenerate", status_code=201)
def regenerate(conversation_id: str, user=Depends(writer), db: Session = Depends(get_db)):
    rate_limit("ai-regenerate:" + user.id, 10, 60)
    conversation = locked_conversation(db, conversation_id)
    inbound = latest_inbound(db, conversation_id)
    if not inbound or inbound.deleted:
        raise HTTPException(400, "Нет входящего сообщения")
    if not get_setting(db, "openai.api_key", ""):
        raise HTTPException(400, "Ключ OpenAI не настроен")
    if not settings(db).enabled or conversation.ai_mode == "off":
        raise HTTPException(409, "AI выключен")
    row = enqueue_draft(db, inbound, manual=True)
    db.commit()
    emit("ai.changed", conversations=[conversation_id])
    return describe(row)


class Decision(EditCheck):
    option_code: str | None = Field(None, max_length=50)
    opened_language: str | None = Field(None, max_length=15)
    final_text: str | None = Field(None, min_length=1, max_length=10000)
    reason: str = Field("", max_length=1000)
    category: Literal["", "incorrect", "irrelevant", "tone", "other"] = ""
    source_language: str | None = Field(None, pattern=r"^[a-z]{2,3}(?:-[A-Za-z]{2,4})?$")
    target_language: str | None = Field(None, pattern=r"^(?:original|client)$|^[a-z]{2,3}(?:-[A-Za-z]{2,4})?$")
    attachment_id: str | None = None
    quoted_message_id: str | None = None


@router.post("/drafts/{draft_id}/send")
@router.post("/drafts/{draft_id}/send-edited")
async def send_draft(
    draft_id: str, body: Decision, user=Depends(writer), db: Session = Depends(get_db)
):
    return await run_in_threadpool(lambda: asyncio.run(_send_draft(draft_id, body, user, db)))


async def _send_draft(draft_id, body, user, db):
    fingerprint = body.model_dump(exclude={"reason", "category", *EditCheck.model_fields, "option_code", "opened_language"})
    if body.option_code:
        fingerprint["option_code"] = body.option_code
    row = db.get(AIDraft, draft_id)
    if not row:
        raise HTTPException(404, "Черновик не найден")
    if row.decision in ("sent", "edited"):
        if row.decided_by != user.id or row.decision_input != fingerprint:
            raise HTTPException(409, "Решение уже принято")
        return describe_message(db.get(Message, row.message_id), db, user.id)
    conversation = db.get(Conversation, row.conversation_id)
    if not conversation:
        raise HTTPException(404, "Диалог не найден")
    if (
        row.decision != "pending"
        or row.state not in ("ready", "escalated")
        or not current(db, row, conversation)
    ):
        raise HTTPException(409, "Черновик устарел. Обновите диалог")
    reading_language = body.source_language or manager_language(user)
    profile = db.get(Customer, conversation.customer_id) if conversation.customer_id else None
    target = (
        reading_language
        if body.target_language == "original"
        else client_language(profile)
        if body.target_language == "client"
        else body.target_language
        or (
            client_language(profile) if profile and profile.translate_outgoing else reading_language
        )
    )
    if not target:
        raise HTTPException(409, "Выберите язык отправки")
    original_body, original_language = row.body, row.language
    cid = row.conversation_id
    cached_reading = (
        original_body
        if reading_language == original_language
        else (row.manager_versions or {}).get(reading_language)
    )
    opened_language = body.opened_language or reading_language
    opened_text = original_body if opened_language == original_language else (row.manager_versions or {}).get(opened_language)
    reference = opened_text if opened_text is not None else original_body
    if body.option_code:
        reference = next((opt["text"] for opt in row.policy.get("options", [])
                          if opt["code"] == body.option_code), None)
        if reference is None:
            raise HTTPException(409, "Выберите вариант черновика заново")
    elif row.policy.get("kind") == "options" and body.final_text is not None:
        # A composer opened before option identifiers were persisted.
        options = row.policy.get("options", [])
        reference = next((opt["text"] for opt in options if opt["text"] == body.final_text), None)
        if reference is None:
            if len(options) != 1:
                raise HTTPException(409, "Выберите исходный вариант черновика. Введённый текст сохранится.")
            reference = options[0]["text"]
    if body.final_text is not None:
        if has_unfilled(body.final_text):
            raise HTTPException(422, "Заполните все метки шаблона перед отправкой")
        edited = body.final_text != reference
        if edited:
            reading_language = source_for_send(body.final_text, reading_language, target, body.target_language)
        confirm_edits(db, body, user.id, cid, [draft_id, body.option_code], body.final_text, reference,
                      chat=conversation if edited else None, customer=profile, translated=reading_language != target)
    db.rollback()
    is_template = row.policy.get("kind") == "template"
    unchanged_template = is_template and (
        body.final_text is None or body.final_text == cached_reading
    )
    if unchanged_template and original_language != "en":
        raise HTTPException(
            409, "В этой версии черновика нет английского эталона. Подготовьте черновик заново."
        )
    if unchanged_template:
        final = await reading_version(db, draft_id, target, for_send=True)
        if not final:
            raise HTTPException(
                409, "Перевод на язык отправки пока недоступен. Повторите отправку позже."
            )
        manager_text = cached_reading or original_body
        if not cached_reading:
            reading_language = original_language
    elif body.final_text is None:
        manager_text = cached_reading or await translate_before_send(
            original_body, original_language or "auto", reading_language
        )
        if changed(original_body, manager_text):
            raise HTTPException(
                422,
                {
                    "code": "translation_values",
                    "source": original_body,
                    "translation": manager_text,
                },
            )
        final = (
            original_body
            if target == original_language
            else await translate_before_send(original_body, original_language or "auto", target)
        )
    else:
        manager_text = body.final_text
        final = await translate_before_send(manager_text, reading_language, target)
    comparison = original_body if unchanged_template or body.final_text is None else manager_text
    if changed(comparison, final):
        raise HTTPException(
            422, {"code": "translation_values", "source": comparison, "translation": final}
        )
    if unchanged_template:
        manager_text = signed_template(manager_text, user.name)
        final = signed_template(final, user.name)
    elif row.policy.get("basis") and manager_text.strip() and not already_signed(manager_text, user.name):
        manager_text = signed_template(manager_text.rstrip(), user.name).rstrip()
        final = signed_template(final.rstrip(), user.name).rstrip()
    if not manager_text.strip():
        raise HTTPException(400, "Введите ответ")
    conversation = locked_conversation(db, cid)
    row = db.scalar(
        select(AIDraft)
        .where(AIDraft.id == draft_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise HTTPException(409, "Черновик удалён. Текст не отправлен")
    if (
        row.decision in ("sent", "edited")
        and row.decided_by == user.id
        and row.decision_input == fingerprint
    ):
        return describe_message(db.get(Message, row.message_id), db, user.id)
    if (
        row.decision != "pending"
        or row.state not in ("ready", "escalated")
        or row.body != original_body
        or not current(db, row, conversation)
    ):
        raise HTTPException(409, "Черновик устарел. Текст не отправлен")
    msg = enqueue(
        db,
        conversation,
        MessageInput(
            client_id=uuid.uuid5(uuid.UUID(row.id), "approved"),
            text=manager_text,
            source_language=reading_language,
            target_language=target,
            attachment_id=body.attachment_id,
            quoted_message_id=body.quoted_message_id,
        ),
        user,
        prepared=(final, reading_language, target),
        exact_template=unchanged_template,
    )
    unchanged_combined = unchanged_template and bool(row.policy.get("basis", {}).get("combined_codes"))
    row.decision = "sent" if body.final_text is None or unchanged_combined else "edited"
    row.final_text, row.final_manager_text, row.final_language = final, manager_text, target
    row.decision_input = fingerprint
    row.decided_by, row.decided_at, row.message_id, row.auto_at = user.id, now(), msg.id, None
    inbound = db.get(Message, row.inbound_id)
    assert inbound is not None
    if not is_stub(inbound):
        db.add(
            ApprovedExample(
                draft_id=row.id,
                intent=row.intent,
                language=target,
                question=inbound.body[:10000],
                reply=final,
                manager_reply=manager_text,
                manager_language=reading_language,
            )
        )
    db.add(AuditEvent(user_id=user.id, action="ai.draft." + row.decision, target=row.id))
    db.commit()
    emit("ai.changed", conversations=[conversation.id])
    emit(conversations=[conversation.id])
    return describe_message(msg, db, user.id)


@router.post("/drafts/{draft_id}/reject")
def reject(draft_id: str, body: Decision, user=Depends(writer), db: Session = Depends(get_db)):
    row = db.get(AIDraft, draft_id)
    if not row:
        raise HTTPException(404, "Черновик не найден")
    locked_conversation(db, row.conversation_id)
    row = db.scalar(
        select(AIDraft)
        .where(AIDraft.id == draft_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert row is not None
    if row.decision == "rejected":
        return describe(row)
    if row.decision != "pending":
        raise HTTPException(409, "Решение уже принято")
    if (not body.category or body.category == "other") and not body.reason.strip():
        raise HTTPException(400, "Укажите причину отклонения")
    row.decision = "rejected"
    row.reason = body.reason.strip()
    row.rejection_category = body.category or "other"
    db.add(
        Message(
            conversation_id=row.conversation_id,
            channel_id=row.conversation_id,
            external_id=str(uuid.uuid4()),
            direction="out",
            author_type="system",
            body="AI-черновик отклонён: " + row.rejection_category,
            status="system",
            is_private_note=True,
            author_id=user.id,
        )
    )
    row.decided_by = user.id
    row.decided_at = now()
    row.auto_at = None
    db.add(AuditEvent(user_id=user.id, action="ai.draft.rejected", target=row.id))
    db.commit()
    emit("ai.changed", conversations=[row.conversation_id])
    return describe(row)


@router.get("/reports/ai")
def report(
    days: int = Query(30, ge=1, le=365), user=Depends(admin_user), db: Session = Depends(get_db)
):
    from datetime import timedelta

    since = now() - timedelta(days=days)
    week = func.date_trunc("week", AIDraft.created_at).label("week")
    rows = db.execute(
        select(
            week,
            AIDraft.intent,
            AIDraft.decision,
            AIDraft.state,
            func.count(),
        )
        .where(AIDraft.created_at >= since)
        .group_by(week, AIDraft.intent, AIDraft.decision, AIDraft.state)
    ).all()
    drafts = db.scalars(
        select(AIDraft)
        .where(AIDraft.created_at >= since)
        .order_by(AIDraft.created_at.desc())
        .limit(100)
    ).all()
    usage = db.scalars(
        select(AIUsage)
        .where(AIUsage.created_at >= since)
        .order_by(AIUsage.created_at.desc())
        .limit(50)
    ).all()
    return {
        "groups": [
            {"week": r[0], "intent": r[1], "decision": r[2], "state": r[3], "count": r[4]}
            for r in rows
        ],
        "month_cost": month_spend(db, settings(db)),
        "recent": [describe(d) for d in drafts],
        "usage": [
            {
                "model": u.model,
                "purpose": u.purpose,
                "tokens_in": u.tokens_in,
                "tokens_out": u.tokens_out,
                "cost_usd": float(u.cost_usd),
                "error": u.error,
                "created_at": u.created_at,
            }
            for u in usage
        ],
    }


@router.post("/drafts/{draft_id}/pause")
def pause_draft(draft_id: str, user=Depends(writer), db: Session = Depends(get_db)):
    row = db.get(AIDraft, draft_id)
    if not row:
        raise HTTPException(404, "Черновик не найден")
    locked_conversation(db, row.conversation_id)
    row = db.scalar(
        select(AIDraft)
        .where(AIDraft.id == draft_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert row is not None
    if row.decision == "auto_sent":
        message = db.get(Message, row.message_id)
        if not message or message.status != "queued" or message.send_started_at:
            raise HTTPException(409, "Отправка уже началась")
        message.status = "cancelled"
        message.next_attempt_at = None
        row.decision = "pending"
        row.message_id = None
        row.decided_at = None
    if row.decision != "pending":
        raise HTTPException(409, "Решение уже принято")
    if row.policy.get("retry_numbers") or row.reason == "checking_catalog":
        row.policy = {**row.policy, "manager_edit": True}
    row.auto_at = None
    row.mode = "draft"
    db.commit()
    emit("ai.changed", conversations=[row.conversation_id])
    return describe(row)


@router.post("/drafts/{draft_id}/reading/retry")
def retry_reading(draft_id: str, user=Depends(current_user), db: Session = Depends(get_db)):
    rate_limit("draft-reading:" + user.id, 5, 60)
    row = db.scalar(select(AIDraft).where(AIDraft.id == draft_id).with_for_update())
    if not row:
        raise HTTPException(404, "Черновик не найден")
    versions = dict(row.manager_versions or {})
    versions.pop("retry_after:" + manager_language(user), None)
    row.manager_versions = versions
    db.commit()
    return {"ok": True}
