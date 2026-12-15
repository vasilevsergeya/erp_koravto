"""Read-only expense invoices. Shipping eligibility is checked separately by EMS."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated
from urllib.parse import quote, urlencode
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session

from app.api.auth import current_user
from app.core.db import get_db
from app.integrations.onec import OneCError, customer_endpoint
from app.services.onec_customers import connection_settings


def order_reader(user=Depends(current_user)):
    if user.role not in ("admin", "manager"):
        raise HTTPException(403, "Заказы доступны менеджерам и администраторам.")


router = APIRouter(prefix="/api/onec-orders", dependencies=[Depends(order_reader)])
DB = Annotated[Session, Depends(get_db)]


class Summary(BaseModel):
    id: UUID
    number: str
    channel: str
    date: datetime
    client: str
    client_code: str
    project: str
    amount: Decimal
    currency: str
    currency_name: str
    country: str
    country_name: str
    status: str


class Page(BaseModel):
    page: int
    page_size: int
    total: int = Field(ge=0)
    orders: list[Summary] = Field(max_length=100)


class Recipient(BaseModel):
    name: str
    street: str
    city: str
    region: str
    postal: str
    email: str
    phone: str


class Item(BaseModel):
    part: str
    kind: str
    kind_name: str
    description: str
    qty: Decimal
    price: Decimal
    amount: Decimal
    weight_kg: Decimal | None
    hs: str
    origin: str


class Detail(Summary):
    posted: bool
    closed: bool
    returns: bool
    carrier: str
    tracking: str
    weight_kg: Decimal | None
    length: Decimal
    width: Decimal
    height: Decimal
    company: str
    recipient: Recipient
    items: list[Item]
    payment: str
    shipping: Decimal
    discount: Decimal
    extra: Decimal
    refunded: Decimal
    comment: str
    client_comment: str


def fetch(db, params):
    (base, username, password), _ = connection_settings(db)
    db.commit()  # Release the session's connection before the call to 1C.
    if not all((base, username, password)):
        raise HTTPException(503, "Подключение к 1С не настроено.")
    try:
        url = customer_endpoint(base).rsplit("/", 1)[0] + "/orders"
        with httpx.Client(
            auth=(username, password),
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(30, connect=5),
        ) as client:
            # The 1C HTTP service reads "+" literally, including between first and last names.
            response = client.get(url + "?" + urlencode(params, quote_via=quote))
        if response.status_code in (401, 403):
            raise HTTPException(403, "Проверьте права чтения накладных и справочников в 1С.")
        if response.status_code == 404:
            if "id" in params and b"invoice_not_found" in response.content:
                raise HTTPException(404, "Накладная удалена или недоступна.")
            raise HTTPException(
                503,
                "В 1С недоступен список заказов. Обновите расширение «Коравто» и нажмите «Обновить».",
            )
        response.raise_for_status()
        return response.json(parse_float=Decimal)
    except httpx.TimeoutException:
        raise HTTPException(504, "1С не ответила вовремя. Повторите запрос.") from None
    except (OneCError, httpx.HTTPError, ValueError):
        raise HTTPException(502, "Не удалось получить заказы из 1С.") from None


@router.get("")
def orders(
    db: DB,
    page: int = Query(1, ge=1, le=1_000_000),
    page_size: int = Query(25, ge=1, le=100),
    q: str = Query("", max_length=100),
) -> Page:
    params: dict[str, int | str] = {"page": page, "page_size": page_size}
    if q.strip():
        params["q"] = q.strip()
    try:
        result = Page.model_validate(fetch(db, params))
    except ValidationError:
        raise HTTPException(502, "Проверьте формат списка заказов в расширении 1С.") from None
    if (
        (result.page, result.page_size) != (page, page_size)
        or len(result.orders) > min(page_size, result.total)
        or len({row.id for row in result.orders}) != len(result.orders)
    ):
        raise HTTPException(502, "Получена некорректная страница заказов из 1С.")
    return result


@router.get("/{order_id}")
def detail(order_id: UUID, db: DB) -> Detail:
    try:
        order = Detail.model_validate(fetch(db, {"id": str(order_id)}))
    except ValidationError:
        raise HTTPException(502, "Проверьте формат карточки заказа в расширении 1С.") from None
    if order.id != order_id:
        raise HTTPException(502, "1С вернула другую накладную. Обновите список заказов.")
    return order
