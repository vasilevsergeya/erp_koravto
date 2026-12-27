import re
from secrets import compare_digest
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.auth import admin_user, current_user
from app.api.inbox import writer
from app.core.db import get_db
from app.core.security import token_hash
from app.core.settings import redis_client
from app.models import AuditEvent
from app.shop import accounts, catalog, orders
from app.shop.inventory import lock_stock, states
from app.shop.models import Entry, Order, Refund

router = APIRouter(prefix="/api/shop")
admin = APIRouter(prefix="/api/store-admin")
DB = Annotated[Session, Depends(get_db)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Email(Input):
    email: str = Field(max_length=254)

    @field_validator("email")
    @classmethod
    def valid(cls, value):
        if not re.fullmatch(
            r"[^@\s<>\x00-\x1f]+@[^@\s<>\x00-\x1f]+\.[^@\s<>\x00-\x1f]+", value, re.ASCII
        ):
            raise ValueError("Invalid email")
        return value.casefold()


class Verify(Email):
    code: str = Field(pattern=r"^[0-9]{8}$")


class Line(Input):
    number: str = Field(min_length=1, max_length=100)
    kind: str = Field(min_length=1, max_length=40)
    qty: int = Field(strict=True, ge=1, le=100)


class Address(Input):
    country_code: str = Field(pattern="^[A-Z]{2}$")
    city: str = Field(min_length=1, max_length=100)
    address1: str = Field(min_length=1, max_length=100)
    address2: str = Field("", max_length=100)
    state_code: str = Field("", max_length=50)
    postal_code: str = Field("", max_length=16)


class Cart(Input):
    items: list[Line] = Field(min_length=1, max_length=100)
    address: Address


class Checkout(Email):
    name: str = Field(min_length=2, max_length=150)
    phone: str = Field(pattern=r"^\+[0-9 ()-]{6,23}$")
    ticket: str = Field(min_length=40, max_length=64)
    service: str = Field(min_length=1, max_length=100)
    use_credit: bool = False


@router.get("/catalog")
def product_list(
    db: DB,
    q: str = Query("", max_length=100),
    after: str = Query("", max_length=100),
    kind: str = Query("", max_length=40),
):
    result = catalog.search(db, q, after, kind)
    for item in result["items"]:
        item.pop("stock_qty", None)
    return result


@router.get("/part")
def product(
    db: DB,
    number: str = Query(min_length=1, max_length=100),
    kind: str = Query(min_length=1, max_length=40),
):
    item = catalog.part(db, number, kind, models=True)
    item.pop("stock_qty", None)
    return item


@router.get("/destinations")
def destinations():
    return orders.provider("destinations")


@router.post("/quote")
def quote(body: Cart, request: Request, db: DB):
    accounts.throttle(request, "rates", 12, 300)
    return orders.quote(db, body)


@router.post("/checkout")
def checkout(body: Checkout, request: Request, db: DB):
    accounts.throttle(request, "checkout", 25, 600)
    ident = orders.checkout(db, body, request)
    return {"id": ident}


class Pay(Input):
    ticket: str = Field("", max_length=64)
    action: Literal["start", "sync"]


@router.post("/orders/{ident}/payment")
def payment(ident: UUID, body: Pay, request: Request, db: DB):
    accounts.throttle(request, "payment", 60, 300)
    row = db.get(Order, str(ident))
    if not row:
        raise HTTPException(404, "Order not found")
    if not body.ticket or not compare_digest(row.ticket, token_hash(body.ticket)):
        identity = accounts.signed_in(db, request)
        if identity.customer_id != row.customer_id:
            raise HTTPException(404, "Order not found")
    return orders.pay(db, row.id, body.action)


@router.post("/account/code")
def code(body: Email, request: Request, db: DB):
    accounts.challenge(db, body.email, request)
    return {"ok": True}


@router.post("/account/verify")
def verify(body: Verify, request: Request, response: Response, db: DB):
    accounts.verify(db, body.email, body.code, request, response)
    return {"ok": True}


@router.post("/account/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get(accounts.COOKIE, "")
    if token:
        redis_client.delete("shop:session:" + token_hash(token))
    response.delete_cookie(
        accounts.COOKIE, path="/api/shop", secure=True, httponly=True, samesite="strict"
    )
    return {"ok": True}


def refund_info(row):
    return {"id": row.id, "amount": row.amount, "state": row.state, "created": row.created}


@router.get("/account")
def account(request: Request, db: DB):
    identity = accounts.signed_in(db, request)
    cid = identity.customer_id
    return {
        "email": identity.value,
        "balance": orders.balance(db, cid),
        "orders": [
            orders.describe(o)
            for o in db.scalars(
                select(Order).where(Order.customer_id == cid).order_by(Order.created.desc())
            )
        ],
        "refunds": [
            refund_info(r)
            for r in db.scalars(
                select(Refund).where(Refund.customer_id == cid).order_by(Refund.created.desc())
            )
        ],
        "ledger": [
            {"amount": e.amount, "reason": e.reason, "created": e.created, "order_id": e.order_id}
            for e in db.scalars(
                select(Entry).where(Entry.customer_id == cid).order_by(Entry.created.desc())
            )
        ],
    }


class RefundRequest(Input):
    amount: int = Field(strict=True, gt=0, le=10**14)
    id: UUID


@router.post("/account/refunds")
def refund(body: RefundRequest, request: Request, db: DB):
    cid = accounts.signed_in(db, request).customer_id
    orders.lock_customer(db, cid)
    row = db.get(Refund, str(body.id))
    if row:
        if row.customer_id != cid or row.amount != body.amount:
            raise HTTPException(409, "Request conflict")
        return refund_info(row)
    if body.amount > orders.balance(db, cid):
        raise HTTPException(409, "Insufficient available balance")
    row = Refund(id=str(body.id), customer_id=cid, amount=body.amount)
    db.add(row)
    orders.record(db, cid, -body.amount, "refund:" + row.id, "refund_requested")
    db.commit()
    return refund_info(row)


@admin.get("/orders")
def admin_orders(db: DB, user=Depends(current_user), offset: int = Query(0, ge=0)):
    rows = db.scalars(
        select(Order).order_by(Order.created.desc(), Order.id).offset(offset).limit(51)
    ).all()
    refunds = db.scalars(
        select(Refund).where(Refund.state == "requested").order_by(Refund.created)
    ).all()
    return {
        "items": [orders.describe(o, True) for o in rows[:50]],
        "more": len(rows) > 50,
        "refunds": [{**refund_info(r), "customer_id": r.customer_id} for r in refunds],
    }


class Fulfillment(Input):
    number: str
    kind: str
    status: Literal["ordered", "processing", "ready", "shipped", "delivered", "unavailable"]


@admin.put("/orders/{ident}/line")
def update_line(ident: UUID, body: Fulfillment, db: DB, user=Depends(writer)):
    row = orders.locked(db, str(ident))
    if not row or row.state != "paid":
        raise HTTPException(409, "Требуется оплаченный заказ")
    lines = [dict(i) for i in row.items]
    index = next(
        (p for p, i in enumerate(lines) if (i["number"], i["kind"]) == (body.number, body.kind)),
        None,
    )
    if index is None:
        raise HTTPException(404, "Позиция не найдена")
    i = lines[index]
    if i["status"] == body.status:
        return orders.describe(row, True)
    if i["status"] == "unavailable" or (
        body.status == "unavailable" and i["status"] in ("shipped", "delivered")
    ):
        raise HTTPException(409, "Проверьте текущий статус позиции")
    i["status"] = body.status
    if body.status == "unavailable":
        orders.lock_customer(db, row.customer_id)
        value = i["price"] * i["qty"]
        if all(j["status"] == "unavailable" for j in lines):
            value += row.shipping["freight"] + row.shipping["duties"]
        already_credited = db.scalar(
            select(func.coalesce(func.sum(Entry.amount), 0)).where(
                Entry.order_id == row.id,
                Entry.amount > 0,
                Entry.reason.in_(["item_unavailable", "unused_amount"]),
            )
        )
        value = min(value, row.total - int(already_credited))
        orders.record(
            db,
            row.customer_id,
            value,
            "unavailable:" + row.id + ":" + str(index),
            "item_unavailable",
            row.id,
        )
    row.items = lines
    db.add(AuditEvent(user_id=user.id, action="shop.line." + body.status, target=row.id))
    db.commit()
    return orders.describe(row, True)


class CreditInput(Input):
    id: UUID
    amount: int = Field(strict=True, gt=0, le=10**14)


@admin.post("/orders/{ident}/credit")
def credit_unused(ident: UUID, body: CreditInput, db: DB, user=Depends(admin_user)):
    row = orders.locked(db, str(ident))
    if not row or row.state != "paid":
        raise HTTPException(409, "Требуется оплаченный заказ")
    orders.lock_customer(db, row.customer_id)
    reference = "unused:" + row.id + ":" + str(body.id)
    previous = db.scalar(select(Entry).where(Entry.reference == reference))
    if previous:
        if previous.amount != body.amount:
            raise HTTPException(409, "Операция уже выполнена с другой суммой")
        return {"ok": True}
    credited = db.scalar(
        select(func.coalesce(func.sum(Entry.amount), 0)).where(
            Entry.order_id == row.id,
            Entry.amount > 0,
            Entry.reason.in_(["item_unavailable", "unused_amount"]),
        )
    )
    if body.amount > row.total - int(credited):
        raise HTTPException(409, "Сумма превышает незачисленную часть заказа")
    orders.record(db, row.customer_id, body.amount, reference, "unused_amount", row.id)
    db.add(AuditEvent(user_id=user.id, action="shop.credit_unused", target=row.id))
    db.commit()
    return {"ok": True}


class Shipment(Input):
    tracking: str = Field(min_length=4, max_length=80, pattern=r"^[a-zA-Z0-9 -]+$")
    status: Literal["preparing", "shipped", "delivered"]


@admin.put("/orders/{ident}/shipment")
def shipment(ident: UUID, body: Shipment, db: DB, user=Depends(writer)):
    row = orders.locked(db, str(ident))
    if not row or row.state != "paid":
        raise HTTPException(409, "Требуется оплаченный заказ")
    row.shipments = [s for s in row.shipments if s["tracking"] != body.tracking] + [
        body.model_dump()
    ]
    db.add(AuditEvent(user_id=user.id, action="shop.shipment", target=row.id))
    db.commit()
    return orders.describe(row, True)


class Resolve(Input):
    status: Literal["returned", "declined"]
    reference: str = Field("", max_length=160)


@admin.put("/refunds/{ident}")
def resolve(ident: UUID, body: Resolve, db: DB, user=Depends(admin_user)):
    row = db.get(Refund, str(ident), with_for_update=True)
    if not row or row.state != "requested":
        raise HTTPException(409, "Заявка уже обработана")
    orders.lock_customer(db, row.customer_id)
    if body.status == "returned":
        if not body.reference:
            raise HTTPException(422, "Укажите номер выполненной операции возврата")
        if db.scalar(select(Refund.id).where(Refund.payment_reference == body.reference)):
            raise HTTPException(409, "Номер возврата уже использован")
        row.payment_reference = body.reference
    else:
        orders.record(db, row.customer_id, row.amount, "declined:" + row.id, "refund_released")
    row.state = body.status
    db.add(AuditEvent(user_id=user.id, action="shop.refund." + body.status, target=row.id))
    db.commit()
    return refund_info(row)


class StockInput(Input):
    number: str = Field(min_length=1, max_length=100)
    kind: str = Field(min_length=1, max_length=40)
    mode: Literal["quantity", "status"]
    quantity: int = Field(strict=True, ge=0, le=10**14)
    available: bool
    version: int = Field(ge=0)


@admin.get("/stock")
def read_stock(db: DB, number: str, kind: str, user=Depends(admin_user)):
    item = catalog.part(db, number, kind)
    key = (item["number"], item["kind"])
    row = states(db, [key]).get(key)
    return {**item, "version": row.version if row else 0}


@admin.put("/stock")
def save_stock(body: StockInput, db: DB, user=Depends(admin_user)):
    item = catalog.part(db, body.number, body.kind)
    row = lock_stock(db, item)
    if row.version != body.version and not (body.version == 0 and row.version == 1):
        raise HTTPException(409, "Остаток изменился. Обновите карточку.")
    if row.mode != body.mode and db.scalar(
        select(Order.id)
        .where(
            Order.state.in_(["awaiting_payment", "capturing"]),
            Order.items.contains([{"number": row.number, "kind": row.kind}]),
        )
        .limit(1)
    ):
        raise HTTPException(409, "Смена режима доступна после завершения резерва.")
    row.mode, row.quantity, row.available = body.mode, body.quantity, body.available
    row.version += 1
    db.add(AuditEvent(user_id=user.id, action="shop.stock", target=row.kind + ":" + row.number))
    db.commit()
    return {"ok": True}
