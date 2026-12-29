from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.api.auth import admin_user, current_user
from app.core.db import get_db
from app.integrations.openai import AIError
from app.models import AuditEvent, Conversation, Customer, QuickReply, QuickReplyRevision
from app.services.outbox import emit
from app.services.reply_templates import BRACKET, UNFILLED, import_templates, layout, render
from app.services.translations import translate_text
from app.template_data.market_replies import bound_codes

router = APIRouter(prefix="/api/reply-templates", tags=["reply templates"])


class Edition(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    body: str = Field(min_length=1, max_length=10000)
    kind: str = Field(min_length=1, max_length=100)
    trigger: Literal["вопрос", "событие"]
    when: str = Field(min_length=1, max_length=2000)
    unless: str = Field(min_length=1, max_length=2000)
    rules: list[str] = Field(max_length=100)
    mode: Literal["base", "fact", "manual"]
    fact: str = Field(default="", max_length=2000)
    manager_note: str = Field(default="", max_length=250)
    active: bool
    review: str = Field(default="", max_length=1000)
    responsible: str = Field(default="", max_length=100)
    review_due: date | None = None
    version: int = Field(ge=0)


class RenderInput(BaseModel):
    version: int = Field(ge=1)
    conversation_id: str
    language: str = Field(default="en", pattern=r"^[a-z]{2,3}(?:-[A-Za-z]{2,4})?$")
    values: dict[str, str] = Field(default_factory=dict, max_length=30)
    groups: list[list[dict[str, str]]] = Field(default_factory=list, max_length=2)


def describe(revision, codes):
    record = revision.snapshot
    return {**record, "version": revision.version, "created_at": revision.created_at,
            "author_id": revision.author_id, **layout(codes.get(record["code"], record["code"]), record["body"])}


def current_versions():
    return select(QuickReplyRevision).join(QuickReply, (
        (QuickReplyRevision.reply_id == QuickReply.id) & (QuickReplyRevision.version == QuickReply.version)
    )).order_by(QuickReply.template_code)


@router.get("")
def available(user=Depends(current_user), db: Session = Depends(get_db)):
    codes = bound_codes(db)
    return [describe(r, codes) for r in db.scalars(current_versions()) if r.snapshot["active"] and r.snapshot["code"] != "T61"]


@router.get("/admin")
def all_templates(user=Depends(admin_user), db: Session = Depends(get_db)):
    codes = bound_codes(db)
    return [describe(r, codes) for r in db.scalars(current_versions())]


@router.post("/import")
def load(user=Depends(admin_user), db: Session = Depends(get_db)):
    count = import_templates(db)
    if count:
        db.add(AuditEvent(user_id=user.id, action="reply_templates.imported", target=str(count)))
    db.commit()
    emit("quick_replies.changed")
    return {"added": count}


@router.get("/{code}/history")
def history(code: str, user=Depends(admin_user), db: Session = Depends(get_db)):
    query = select(QuickReplyRevision).join(QuickReply).where(QuickReply.template_code == code)
    codes = bound_codes(db)
    return [describe(r, codes) for r in db.scalars(query.order_by(QuickReplyRevision.version.desc()))]


def publish(code, row, data, user, db):
    codes = bound_codes(db)
    record = data.model_dump(mode="json", exclude={"version"})
    if record["mode"] != "fact" and code != "T70":
        record["manager_note"] = ""
    record.update(code=code, body=record["body"].replace("\r\n", "\n").rstrip("\n") + "\n")
    try:
        if any(not record[key].strip() for key in ("title", "body", "kind", "when", "unless")):
            raise ValueError("Заполните обязательные поля")
        if record["mode"] == "fact" and not record["fact"].strip():
            raise ValueError("Укажите подтверждающий источник")
        if record["review"] and not (record["responsible"] and record["review_due"]):
            raise ValueError("Укажите ответственного и срок проверки")
        if any(not (r in {"S01", "S02"} or r.isascii() and r.isdecimal() and 1 <= int(r) <= 66) for r in record["rules"]):
            raise ValueError("Неизвестный номер правила")
        layout(codes.get(code, code), record["body"])
        if code == "T61" and "[PRODUCT LINK]" not in record["body"].splitlines():
            raise ValueError("T61: нужна строка [PRODUCT LINK] под первой позицией")
        if code == "T19" and (
            "was shipped on [SHIP DATE] by [CARRIER]." not in record["body"]
            or "Track your parcel: [TRACKING LINK]\n\n" not in record["body"]
            or "[TRACKING NUMBER]" not in record["body"] or "#[ORDER NUMBER]" not in record["body"]
        ):
            raise ValueError("Сохраните номер заказа, фразу об отправке, трек-номер и абзац со ссылкой")
        if UNFILLED.search(BRACKET.sub("", record["body"])):
            raise ValueError("Используйте утверждённые квадратные метки")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    if row is None:
        row = QuickReply(template_code=code, version=1)
        db.add(row)
    else:
        if row.version != data.version:
            raise HTTPException(409, "Шаблон уже изменён. Обновите список")
        previous = db.get(QuickReplyRevision, (row.id, row.version))
        if {**{"responsible": "", "review_due": None, "manager_note": ""}, **previous.snapshot} == record:
            return describe(previous, codes)
        row.version += 1
    row.body, row.title = record["body"], record["title"]
    db.flush()
    revision = QuickReplyRevision(reply_id=row.id, version=row.version, snapshot=record, author_id=user.id)
    db.add(revision)
    db.add(AuditEvent(user_id=user.id, action="reply_template.published", target=code))
    db.commit()
    emit("quick_replies.changed")
    return describe(revision, codes)


@router.post("")
def create(data: Edition, user=Depends(admin_user), db: Session = Depends(get_db)):
    db.execute(text("SELECT pg_advisory_xact_lock(734061)"))
    codes = db.scalars(select(QuickReply.template_code).where(QuickReply.template_code.is_not(None)))
    number = max((int(code[1:]) for code in codes), default=59) + 1
    return publish(f"T{number:02d}", None, data, user, db)


@router.put("/{code}")
def revise(code: str, data: Edition, user=Depends(admin_user), db: Session = Depends(get_db)):
    row = db.scalar(select(QuickReply).where(QuickReply.template_code == code).with_for_update())
    if not row:
        raise HTTPException(404, "Шаблон не найден")
    return publish(code, row, data, user, db)


@router.post("/{code}/render")
async def fill(code: str, data: RenderInput, user=Depends(current_user), db: Session = Depends(get_db)):
    if code == "T61":
        raise HTTPException(422, "Список T61 собирается по результатам проверки каталога")
    revision = db.scalar(current_versions().where(QuickReply.template_code == code))
    if not revision or not revision.snapshot["active"] or revision.version != data.version:
        raise HTTPException(409, "Обновите список шаблонов")
    conversation = db.get(Conversation, data.conversation_id)
    if not conversation:
        raise HTTPException(404, "Диалог не найден")
    customer = db.get(Customer, conversation.customer_id) if conversation.customer_id else None
    values = data.values.copy()
    if code == "T19":
        from app.services.ai_config import settings
        from app.services.onec_customers import customer_snapshot
        from app.services.shipment_reply import manual_shipment

        values.update(manual_shipment(db, customer_snapshot(conversation, db), values, settings(db)))
    layout_code = bound_codes(db).get(code, code)
    body = revision.snapshot["body"]
    revision_number = revision.version
    name = customer.name if customer and customer.name_manual else ""
    sender_name, user_id = user.name, user.id
    db.rollback()
    try:
        if code in ("T33", "T77") and "[PRODUCT LINK]" in body:
            from app.services.reply_templates import value_for
            from app.services.site_prices import quick_link
            values["product_link"] = await quick_link(value_for("part_no", values))
        result = render(layout_code, body, values, data.groups, name, sender_name)
        if len(result) > 10000:
            raise ValueError("Текст превышает лимит сообщения")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    from app.services.translation_values import render_proof
    if data.language != "en":
        try:
            translated = await translate_text(result, "en", data.language)
        except AIError:
            raise HTTPException(502, "Не удалось подготовить перевод шаблона") from None
        from app.services.translation_values import changed
        if UNFILLED.search(translated) or changed(result, translated):
            raise HTTPException(422, {"code":"translation_values", "source":result, "translation":translated})
        result = translated
    proof = render_proof(user_id, data.conversation_id, code, revision_number, result)
    return {"text": result, "language": data.language, "template_proof": proof}
