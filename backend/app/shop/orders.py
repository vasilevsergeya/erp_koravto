import asyncio
import logging
import secrets
from datetime import timedelta

import httpx
from fastapi import HTTPException
from sqlalchemy import delete, func, select

from app.core.config import config
from app.core.db import SessionLocal
from app.core.security import token_hash
from app.models import Customer, now, uid
from app.shop.accounts import customer_for, signed_in
from app.api.nomenclature import canonical_type
from app.shop.catalog import part
from app.shop.inventory import lock_stock, require_available
from app.shop.models import Entry, Order, Quote, Stock

HOLD = timedelta(minutes=30)
log = logging.getLogger("crm")


def provider(path, data=None):
    try:
        with httpx.Client(timeout=httpx.Timeout(90, connect=3), trust_env=False) as client:
            response = client.request(
                "GET" if data is None else "POST",
                "http://shop-provider:8080/" + path,
                **({} if data is None else {"json": data}),
            )
        if response.status_code == 422:
            detail = response.json().get("detail")
            raise HTTPException(
                422, detail if isinstance(detail, str) else "Check your delivery details"
            )
        response.raise_for_status()
        return response.json()
    except (ValueError, httpx.HTTPError):
        raise HTTPException(503, "The provider is unavailable. Please try again.") from None


def quote(db, body):
    cart = {}
    for line in body.items:
        k = line.number.upper(), canonical_type(line.kind)
        cart[k] = cart.get(k, 0) + line.qty
    if sum(cart.values()) > 100:
        raise HTTPException(422, "A shipment can contain up to 100 units")
    items = []
    for (number, kind), qty in sorted(cart.items()):
        item = part(db, number, kind)
        if item["price"] <= 0:
            raise HTTPException(409, f"Price unavailable for {number}")
        require_available(item, qty)
        items.append({**item, "qty": qty})
    address = body.address.model_dump()
    db.commit()
    options = provider("rates", {"address": address, "items": items})
    if not options:
        raise HTTPException(422, "No delivery options available")
    ticket = secrets.token_urlsafe(36)
    db.add(
        Quote(
            id=token_hash(ticket),
            address=address,
            items=items,
            options=options,
            expires=now() + HOLD,
        )
    )
    db.commit()
    return {
        "ticket": ticket,
        "options": options,
        "subtotal": sum(i["qty"] * i["price"] for i in items),
    }


def balance(db, customer_id):
    return int(
        db.scalar(
            select(func.coalesce(func.sum(Entry.amount), 0)).where(Entry.customer_id == customer_id)
        )
    )


def lock_customer(db, customer_id):
    return db.scalar(select(Customer).where(Customer.id == customer_id).with_for_update())


def record(db, customer_id, amount, reference, reason, order_id=None):
    if amount:
        db.add(
            Entry(
                customer_id=customer_id,
                amount=amount,
                reference=reference,
                reason=reason,
                order_id=order_id,
            )
        )


def checkout(db, body, request):
    ticket = token_hash(body.ticket)
    q = db.scalar(select(Quote).where(Quote.id == ticket).with_for_update())
    existing = db.scalar(select(Order).where(Order.ticket == ticket))
    if existing:
        return existing.id
    if not q or q.expires <= now():
        raise HTTPException(409, "Delivery quote expired. Get new rates.")
    shipping = next((o for o in q.options if o["code"] == body.service), None)
    if not shipping:
        raise HTTPException(422, "Select a quoted shipping service")
    customer = customer_for(db, body.email, body.name)
    lock_customer(db, customer.id)
    if body.use_credit:
        ident = signed_in(db, request)
        if ident.customer_id != customer.id:
            raise HTTPException(403, "Sign in with the checkout email")
    items = []
    for line in q.items:
        fresh = part(db, line["number"], line["kind"])
        for field in ("price", "weight", "length", "width", "height"):
            if fresh[field] != line[field]:
                raise HTTPException(409, "Part details changed. Get new shipping rates.")
        stock = lock_stock(db, fresh)
        qty = line["qty"]
        require_available(
            {
                "number": stock.number,
                "mode": stock.mode,
                "quantity": stock.quantity,
                "available": stock.quantity > 0 if stock.mode == "quantity" else stock.available,
            },
            qty,
        )
        if stock.mode == "quantity":
            stock.quantity -= qty
            stock.version += 1
        items.append(
            {k: line[k] for k in ("number", "kind", "name", "price", "qty")}
            | {"reserved": stock.mode == "quantity", "status": "ordered"}
        )
    total = sum(i["price"] * i["qty"] for i in items) + shipping["freight"] + shipping["duties"]
    credit = min(total, balance(db, customer.id)) if body.use_credit else 0
    order = Order(
        id=uid(),
        ticket=ticket,
        customer_id=customer.id,
        email=body.email,
        address={**q.address, "name": body.name, "phone": body.phone},
        shipping=shipping,
        items=items,
        total=total,
        credit=credit,
        state="paid" if total == credit else "awaiting_payment",
        expires=now() + HOLD,
    )
    db.add(order)
    db.flush()
    record(db, customer.id, -credit, "order:" + order.id, "purchase", order.id)
    db.commit()
    return order.id


def payment_data(row):
    return {
        "id": row.id,
        "due": row.total - row.credit,
        "name": row.address["name"],
        "address": row.address,
        "paypal_id": row.paypal_id,
        "return_url": config().public_url + "/shop/?order=" + row.id,
    }


def locked(db, ident):
    return db.scalar(
        select(Order)
        .where(Order.id == ident)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def release(db, row):
    lock_customer(db, row.customer_id)
    for line in row.items:
        if line["reserved"]:
            s = db.get(Stock, (line["number"], line["kind"]), with_for_update=True)
            s.quantity += line["qty"]
            s.version += 1
    record(db, row.customer_id, row.credit, "expired:" + row.id, "reservation_released", row.id)
    row.state = "expired"


def pay(db, ident, action):
    row = locked(db, ident)
    if row.state == "awaiting_payment" and row.expires <= now():
        release(db, row)
        db.commit()
    if row.state not in ("awaiting_payment", "capturing"):
        return {"id": ident, "state": row.state}
    data = payment_data(row)
    if action == "sync" and not row.paypal_id:
        return {"id": ident, "state": row.state}
    db.commit()  # Never wait on PayPal with a PostgreSQL row lock.
    remote = provider("payment/" + ("start" if action == "start" else "inspect"), data)
    row = locked(db, ident)
    if row.state not in ("awaiting_payment", "capturing"):
        return {"id": ident, "state": row.state}
    if row.paypal_id and row.paypal_id != remote["id"]:
        raise HTTPException(409, "Payment reference changed")
    row.paypal_id = data["paypal_id"] = remote["id"]
    if remote["capture_id"]:
        row.capture_id, row.state = remote["capture_id"], "paid"
    elif remote["state"] == "APPROVED" and action != "start":
        if row.state == "awaiting_payment" and row.expires <= now():
            release(db, row)
        else:
            row.state = "capturing"
            db.commit()  # A timeout after capture must keep the units reserved for reconciliation.
            remote = provider("payment/capture", data)
            row = locked(db, ident)
            if remote["capture_id"] and row.state == "capturing":
                row.capture_id, row.state = remote["capture_id"], "paid"
    elif remote["state"] == "VOIDED":
        release(db, row)
    db.commit()
    return {"id": ident, "state": row.state, "approval_url": remote.get("approval_url")}


def maintain():
    with SessionLocal() as db:
        expired = db.scalars(
            select(Order)
            .where(Order.state == "awaiting_payment", Order.expires <= now())
            .order_by(Order.expires)
            .limit(50)
            .with_for_update(skip_locked=True)
        ).all()
        for row in expired:
            release(db, row)
        db.execute(delete(Quote).where(Quote.expires < now() - timedelta(days=1)))
        db.commit()
        # Captures already submitted are retried even when the checkout tab has closed.
        pending = db.scalars(
            select(Order.id)
            .where(Order.state.in_(["awaiting_payment", "capturing"]), Order.paypal_id.is_not(None))
            .order_by(Order.state.desc(), func.random())
            .limit(12)
        ).all()
        db.commit()
        for ident in pending:
            try:
                pay(db, ident, "sync")
            except HTTPException:
                db.rollback()


async def maintenance_loop():
    while True:
        try:
            await asyncio.to_thread(maintain)
        except Exception as exc:
            log.warning("shop.reconcile_failed", extra={"error_type": type(exc).__name__})
        await asyncio.sleep(45)


def describe(row, admin=False):
    items = [{k: v for k, v in i.items() if k != "reserved"} for i in row.items]
    data = {
        "id": row.id,
        "state": row.state,
        "created": row.created,
        "items": items,
        "shipping": row.shipping,
        "shipments": row.shipments,
        "total": row.total,
        "credit": row.credit,
    }
    if admin:
        data.update(
            customer_id=row.customer_id,
            email=row.email,
            address=row.address,
            capture_id=row.capture_id,
        )
    return data
