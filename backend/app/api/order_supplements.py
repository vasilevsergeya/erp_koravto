"""Order-specific requests for an additional payment. 1C owns the invoice and its status."""

import re
import secrets
from decimal import Decimal
from typing import Annotated
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError, field_validator
from redis import RedisError

from app.api.auth import current_user
from app.api.onec_orders import DB, order_reader
from app.core.security import decrypt, encrypt, token_hash
from app.core.settings import redis_client
from app.integrations.onec import OneCError, customer_endpoint
from app.models import AuditEvent, User
from app.services.onec_customers import connection_settings

router = APIRouter(
    prefix="/api/onec-orders/{order_id}/supplement", dependencies=[Depends(order_reader)]
)
Actor = Annotated[User, Depends(current_user)]
CHANGED = "Данные заказа или причины изменились. Обновите заказ и проверьте доплату заново."
UNKNOWN = "Не удалось подтвердить результат. Проверьте счёт в 1С и PayPal до новой отправки."
EXPIRED = "Подтверждение уже использовано или устарело. Обновите данные заказа."
LEGACY = "Для работы с доплатами обновите расширение «Коравто» в 1С."


class Reason(BaseModel):
    id: UUID
    name: str = Field(min_length=1)
    template: str = Field(exclude=True)


class Supplement(BaseModel):
    id: UUID
    number: str = Field(min_length=1)
    version: str = Field(min_length=1, max_length=128)
    channel: str
    client: str
    email: str
    can_write: StrictBool
    reasons: list[Reason]
    reason_id: UUID | None
    reason: str
    purpose: str
    amount: Decimal
    note: str
    invoice_id: str
    status: str
    sent: StrictBool
    letter_sent: StrictBool


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    version: str = Field(min_length=1, max_length=128)
    reason_id: UUID
    amount: str = Field(pattern=r"^[0-9]{1,8}([.,][0-9]{1,2})?$")
    purpose: str = Field(min_length=1, max_length=200)
    note: str = Field(default="", max_length=400)

    @field_validator("amount")
    @classmethod
    def dollars(cls, value: str) -> str:
        value_usd = Decimal(value.replace(",", "."))
        if value_usd <= 0:
            raise ValueError("Укажите сумму больше нуля.")
        return format(value_usd, ".2f")

    @field_validator("purpose", "note")
    @classmethod
    def text(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Недопустимый символ")
        return value


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")
    confirmed: StrictBool
    replace: StrictBool


def connection(db):
    (base, username, password), fingerprint = connection_settings(db)
    db.commit()
    if not all((base, username, password)):
        raise HTTPException(503, "Подключение к 1С не настроено.")
    try:
        url = customer_endpoint(base).rsplit("/", 1)[0] + "/order-supplement"
    except OneCError:
        raise HTTPException(503, "Проверьте адрес подключения к 1С.") from None
    return url, (username, password), fingerprint


def exchange(conn, order_id: UUID, payload: dict | None = None) -> dict:
    url, auth, _ = conn
    error = UNKNOWN if payload else "Не удалось получить данные доплаты из 1С."
    try:
        with httpx.Client(
            auth=auth,
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(75 if payload else 15, connect=5),
        ) as client:
            response = (
                client.post(url, json=payload)
                if payload is not None
                else client.get(url, params={"id": str(order_id)})
            )
        if response.status_code in (401, 403):
            raise HTTPException(403, "В 1С недостаточно прав для работы с доплатами.")
        if response.status_code in (404, 405):
            if b"invoice_not_found" in response.content:
                raise HTTPException(404, "Заказ не найден в 1С.")
            raise HTTPException(503, LEGACY)
        if response.status_code == 409:
            raise HTTPException(409, CHANGED)
        data = response.json(parse_float=Decimal)
        if not isinstance(data, dict):
            raise ValueError
        if response.status_code != 200:
            reason = data.get("error")
            if reason == "recipient_required":
                raise HTTPException(422, "Проверьте email контрагента и получателя в 1С.")
            if reason == "draft_failed":
                raise HTTPException(
                    502, "Не удалось создать счёт PayPal. Проверьте настройки в 1С."
                )
            raise ValueError
        if data.get("id") != str(order_id):
            raise ValueError
        return data
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, error) from None


def read(conn, order_id: UUID) -> Supplement:
    try:
        return Supplement.model_validate(exchange(conn, order_id))
    except ValidationError:
        raise HTTPException(502, "Проверьте формат данных доплаты в расширении 1С.") from None


@router.get("")
def get_supplement(order_id: UUID, db: DB, response: Response) -> Supplement:
    response.headers["Cache-Control"] = "no-store"
    return read(connection(db), order_id)


def cache_key(token, user_id, order_id, fingerprint) -> str:
    return "crm:supplement:" + token_hash(f"{user_id}:{order_id}:{fingerprint}:{token}")


@router.post("/preview")
def preview(order_id: UUID, draft: Draft, db: DB, user: Actor, response: Response):
    response.headers["Cache-Control"] = "no-store"
    conn = connection(db)
    state = read(conn, order_id)
    if not state.can_write:
        raise HTTPException(403, "В 1С нет прав на изменение заказа.")
    reason = next((r for r in state.reasons if r.id == draft.reason_id), None)
    if reason is None or state.version != draft.version:
        raise HTTPException(409, CHANGED)
    if not state.client or not re.fullmatch(r"[^\s,;<>@]+@[^\s,;<>@]+\.[^\s,;<>@]+", state.email):
        raise HTTPException(422, "Проверьте имя и email получателя в 1С.")
    letter = (
        reason.template.replace("{Клиент}", state.client)
        .replace("{Заказ}", state.channel or state.number)
        .replace("{СуммаДоплаты}", draft.amount)
        .replace("\r\n", "\n")
        .replace("\r", "\n")
    ).strip()
    values = dict(
        number=state.number,
        channel=state.channel,
        client=state.client,
        email=state.email,
        reason=reason.name,
        amount=draft.amount,
        purpose=draft.purpose,
        note=draft.note,
        letter=letter,
        previous_invoice_id=state.invoice_id,
    )
    # A one-use preview is bound to the employee, order and configured 1C connection.
    # Do not accept recipient, invoice ID or the text of the email from the browser.
    token = secrets.token_urlsafe(32)
    key = cache_key(token, user.id, order_id, conn[2])
    payload = dict(values, id=str(order_id), version=state.version, reason_id=str(reason.id))
    try:
        redis_client.setex(key, 600, encrypt(payload, key))
    except RedisError:
        raise HTTPException(503, "Предпросмотр недоступен. Повторите позже.") from None
    return {**values, "token": token}


@router.post("/confirm")
def confirm(order_id: UUID, body: Confirmation, db: DB, user: Actor):
    if not body.confirmed:
        raise HTTPException(422, "Подтвердите отправку счёта.")
    conn = connection(db)
    key = cache_key(body.token, user.id, order_id, conn[2])
    try:
        # Atomic consumption prevents a second submission even after an HTTP timeout.
        raw = redis_client.getdel(key)
    except RedisError:
        raise HTTPException(
            503, "Не удалось проверить подтверждение. Отправка не начата."
        ) from None
    if not isinstance(raw, (str, bytes)) or not raw:
        raise HTTPException(409, EXPIRED)
    payload = decrypt(raw.decode("ascii") if isinstance(raw, bytes) else raw, key)
    if bool(payload["previous_invoice_id"]) != body.replace:
        raise HTTPException(409, "Проверьте предыдущий счёт и подтвердите создание нового.")
    db.add(AuditEvent(user_id=user.id, action="order.supplement.confirmed", target=str(order_id)))
    db.commit()
    data = exchange(conn, order_id, {**payload, "confirmed": True, "replace": body.replace})
    invoice = data.get("invoice_id")
    if (
        not isinstance(invoice, str)
        or not re.fullmatch(r"INV2-[a-zA-Z0-9-]{10,95}", invoice)
        or invoice == payload["previous_invoice_id"]
        or type(data.get("sent")) is not bool
        or type(data.get("letter_sent")) is not bool
    ):
        raise HTTPException(502, UNKNOWN)
    if not data["sent"]:
        return dict(
            warning=True,
            message="Счёт сохранён в 1С, но отправка не подтверждена. Проверьте его в PayPal до создания нового.",
        )
    if not data["letter_sent"]:
        return dict(
            warning=True,
            message="Счёт PayPal отправлен. "
            + (
                "Отправка отдельного письма не подтверждена. Проверьте почту, повторный счёт не нужен."
                if payload["letter"]
                else "Для этой причины в 1С нет шаблона отдельного письма."
            ),
        )
    return dict(
        warning=False, message="Счёт PayPal и письмо отправлены. Заказ в 1С ожидает доплату."
    )
