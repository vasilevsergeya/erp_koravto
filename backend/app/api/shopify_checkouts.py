from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import Date, cast, func, select
from sqlalchemy.orm import Session

from app.api.auth import current_user
from app.core.db import get_db
from app.integrations.shopify_checkouts import SHOP
from app.models import Customer, ShopifyCheckout, ShopifySync

router = APIRouter(prefix="/api/shopify/checkouts", dependencies=[Depends(current_user)])
Project = Literal["all", "fuelparts", "korean_parts"]
Status = Literal["all", "open", "completed", "archived", "conflict"]
Period = Literal["day", "week", "month"]
ZONE = ZoneInfo("Asia/Seoul")
cart = ShopifyCheckout


def filters(project, status, start, end):
    if start and end and start > end:
        raise HTTPException(422, "Начало периода позже окончания")
    predicates = [~cart.source_hidden]
    predicates.extend(
        {
            "all": (),
            "open": (cart.completed_at.is_(None), cart.closed_at.is_(None)),
            "completed": (cart.completed_at.is_not(None),),
            "archived": (cart.completed_at.is_(None), cart.closed_at.is_not(None)),
            "conflict": (cart.match_state == "conflict",),
        }[status]
    )
    if project != "all":
        predicates.append(cart.project == project)
    if start:
        predicates.append(cart.created_at >= datetime.combine(start, time.min, ZONE))
    if end:
        predicates.append(cart.created_at <= datetime.combine(end, time.max, ZONE))
    return predicates


def local_day():
    return cast(func.timezone(ZONE.key, cart.created_at), Date)


def checkout_prices(c):
    lines = []
    subtotal = Decimal(0) if c.items else None
    for item in c.items:
        price = item.get("price")
        amount = None if price in (None, "") else Decimal(str(price)) * item["quantity"]
        subtotal = subtotal + amount if subtotal is not None and amount is not None else None
        lines.append({**item, "line_total": str(amount) if amount is not None else None})
    delivery = c.shipping_amount
    total = c.total
    adjustment = None
    if subtotal is not None and delivery is not None and total is not None:
        adjustment = total - subtotal - delivery
    return {
        "items": lines,
        "items_total": str(subtotal) if subtotal is not None else None,
        "shipping_amount": str(delivery) if delivery is not None else None,
        "adjustment": str(adjustment) if adjustment else None,
        "total": str(total) if total is not None else None,
    }


@router.get("")
def list_checkouts(
    status: Status = "all",
    project: Project = "all",
    sort: Literal["day_amount", "date", "amount"] = "day_amount",
    date_order: Literal["desc", "asc"] = "desc",
    amount_order: Literal["desc", "asc"] = "desc",
    start: date | None = None,
    end: date | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(40, ge=1, le=100),
    db: Session = Depends(get_db),
):
    conditions = filters(project, status, start, end)
    dt = cart.created_at.desc() if date_order == "desc" else cart.created_at.asc()
    day = local_day()
    amount = cart.total.desc() if amount_order == "desc" else cart.total.asc()
    amounts = [cart.currency.asc(), amount.nulls_last()]
    order = {
        "date": [dt],
        "amount": [*amounts, dt],
        "day_amount": [day.desc() if date_order == "desc" else day.asc(), *amounts, dt],
    }[sort]
    total = db.scalar(select(func.count()).select_from(cart).where(*conditions))
    rows = db.execute(
        select(cart, Customer.name, day)
        .outerjoin(Customer, Customer.id == cart.customer_id)
        .where(*conditions)
        .order_by(*order, cart.project, cart.id.desc())
        .offset(offset)
        .limit(limit)
    )
    items = [
        {
            "id": str(c.id),
            "project": c.project,
            "day": day_key,
            "name": c.name,
            "buyer": c.buyer,
            "customer_name": customer_name,
            "customer_id": c.customer_id,
            "match": c.match_state,
            "email": c.email,
            "phone": c.phone,
            **checkout_prices(c),
            "currency": c.currency,
            "created_at": c.created_at,
            "status": "completed" if c.completed_at else "archived" if c.closed_at else "open",
        }
        for c, customer_name, day_key in rows
    ]
    state = db.get(ShopifySync, SHOP)
    korean = db.get(ShopifySync, "korean.parts")
    return {
        "items": items,
        "total": total,
        "synced_through": state.synced_through,
        "korean_synced_through": korean.synced_through,
        "syncing": state.window_end is not None,
        "error": state.error,
    }


def bucket_start(value, period):
    if period == "month":
        return value.replace(day=1)
    if period == "week":
        return value - timedelta(days=value.weekday())
    return value


@router.get("/chart")
def checkout_chart(
    status: Status = "all",
    project: Project = "all",
    period: Period = "week",
    start: date | None = None,
    end: date | None = None,
    db: Session = Depends(get_db),
):
    bucket = cast(func.date_trunc(period, func.timezone(ZONE.key, cart.created_at)), Date)
    result = db.execute(
        select(bucket, cart.currency, func.count(), func.sum(cart.total), func.count(cart.total))
        .where(*filters(project, status, start, end))
        .group_by(bucket, cart.currency)
        .order_by(bucket, cart.currency)
    )
    points = {}
    currencies = set()
    for key, currency, count, amount, priced in result:
        point = points.setdefault(key, {"date": key, "count": 0, "totals": {}, "unpriced": 0})
        point["count"] += count
        point["unpriced"] += count - priced
        if amount is not None:
            point["totals"][currency] = str(amount)
            currencies.add(currency)
    series = []
    if points:
        day = bucket_start(start or min(points), period)
        last = bucket_start(end or max(points), period)
        while day <= last:
            if len(series) >= 12000:
                raise HTTPException(422, "Сократите период или выберите более крупный шаг")
            series.append(points.get(day, {"date": day, "count": 0, "totals": {}, "unpriced": 0}))
            if day == last:
                break
            day = (
                (day + timedelta(days=32)).replace(day=1)
                if period == "month"
                else day + timedelta(days=7 if period == "week" else 1)
            )
    return {"points": series, "currencies": sorted(currencies), "timezone": ZONE.key}
