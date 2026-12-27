"""Look up order facts only for a classified order question. No message transport."""
import asyncio
import re
import sqlite3
from contextlib import closing
from datetime import date
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from app.core.db import SessionLocal
from app.integrations.onec import OneCError
from app.models import now
from app.services.onec_customers import connection_settings, refresh_customer
from app.services.parts_pricing import CATALOG

TIMEOUT = 15
KST = ZoneInfo("Asia/Seoul")
HOLD = {"Отменён", "Отменен", "Отмена", "Отменить", "На удержании", "Ожидаем доплату"}
SHIPPED = {"Отправлен", "Доставлен"}
READY = {"Упакован", "Готов к отправке"}
UNPAID = {"не оплачен", "не оплачено", "неоплачен", "неоплачено", "unpaid", "not paid", "pending"}


def order_date(order):
    try:
        return date.fromisoformat(order.get("date") or "")
    except (ValueError, TypeError):
        return None


def choose_order(snapshot, requested, manual=(), *, wording="", days=90):
    """Do not fall back to another invoice when an explicit identifier fails."""
    labels = {
        "number_1c": r"(?:1[cс]|onec)\s*(?:order|заказ|номер|number)?",
        "sales_channel_number": r"(?:sales channel|канал[а]? продаж)\s*(?:order|номер|number)?",
    }
    typed = [
        (field, n)
        for field, label in labels.items()
        for n in re.findall(label + r"\s*[#№:]?\s*([A-Z0-9-]*\d[A-Z0-9-]*)", wording, re.I)
    ]
    projects = set(re.findall(r"(?<!\w)(fuelparts|korean[.]parts)(?!\w)", wording.casefold()))
    if snapshot.get("error") or snapshot.get("stale") or snapshot.get("status") == "unavailable":
        return None, "", "onec_stale" if snapshot.get("stale") else "onec_unavailable", ""
    if snapshot.get("status") == "multiple" or len(snapshot.get("clients", [])) > 1:
        return None, "", "ambiguous_order", ""
    if snapshot.get("status") != "matched":
        return None, "", "missing_order", ""
    references = set(typed)
    typed_values = {number for _, number in typed}
    references.update(("number", n) for n in requested if n not in typed_values)
    if not references:
        references.update(("number", n) for n in manual if n)
    orders = [o for c in snapshot.get("clients", []) for o in c.get("orders", [])
              if not projects or str(o.get("project", "")).casefold() in projects]
    if references:
        matches = [o for o in orders if any(o.get(k) == n for k, n in references)]
    else:
        today = now().astimezone(KST).date()
        matches = [o for o in orders if not o.get("cancelled") and not o.get("fully_returned")
                   and (day := order_date(o)) and 0 <= (today - day).days < days]
    if not matches:
        return None, "", "missing_order", ""
    if len(matches) > 1:
        labels = [f'№{o.get("number") or o.get("number_1c")} ({o.get("date") or "без даты"})'
                  for o in matches]
        return None, "", "ambiguous_order", "Уточните заказ. " + ", ".join(labels)
    order = matches[0]
    number = next((n for k, n in [*typed, *sorted(references)] if order.get(k) == n),
                  order.get("number") or order.get("number_1c"))
    if not number:
        return None, "", "missing_order", ""
    return order, number, "", ""


def as_tracking(order, number, snapshot):
    if order.get("cancelled") or order.get("fully_returned"):
        return {}, "order_needs_manager"
    if not (order.get("shipping_number") or "").strip():
        return {}, "missing_tracking"
    return dict(tracking=order["shipping_number"], order_no=number, source="1C",
                at=str(snapshot.get("checked_at"))), ""


def _get(params):
    from app.api.onec_orders import fetch_connected

    with SessionLocal() as db:
        link = connection_settings(db)[0]
    return fetch_connected(link, params)


def same_invoice(order, row):
    """Same namespace as DialogInvoice, with an additional date check across 1C numbering years."""
    if order_date(order) and order_date(order) != row.date.date():
        return False
    if order.get("project") and order["project"].strip() != row.project.strip():
        return False
    if order.get("sales_channel_number") and order["sales_channel_number"].strip() != row.channel.strip():
        return False
    if order.get("number_1c"):
        return order["number_1c"].strip() == row.number.strip()
    return order["number"].strip() in (row.number.strip(), row.channel.strip())


async def invoice_id(order):
    from app.api.onec_orders import parse_page

    if order.get("order_id"):
        return str(UUID(order["order_id"]))
    # The legacy contact response can contain the 1C number but no invoice UUID.
    params = dict(q=(order.get("number_1c") or order["number"]).strip(), page=1, page_size=100)
    if not params["q"]:
        return None
    page = parse_page(await asyncio.to_thread(_get, params), params)
    matches = [r for r in page.orders if same_invoice(order, r)]
    if len(matches) == 1 and len(page.orders) == page.total:
        return str(matches[0].id)


async def fetch_detail(order_id):
    from app.api.onec_orders import Detail

    return Detail.model_validate(await asyncio.to_thread(_get, {"id": order_id}))


def item_names(items):
    from app.services.order_warnings import line_name

    try:
        with closing(sqlite3.connect(CATALOG.as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
            db.row_factory = sqlite3.Row
            return [line_name(db, item)[0] for item in items]
    except (OSError, sqlite3.Error):
        return [" ".join(x.description.split()) for x in items]


def receipt(detail, cfg, number, checked):
    """Only derived fields may cross the boundary to draft assembly."""
    status = detail.status.strip()
    items = detail.items
    valid = (detail.receipt_status == "ok" and not detail.extra_received and bool(items)
             and all(x.part.strip() and x.qty > 0 and x.received_qty is not None
                     and x.received_qty >= 0 for x in items))
    complete = [x.received_qty >= x.qty for x in items] if valid else []
    count = sum(complete) if valid else None
    basis = dict(number=number, status=status, received=count, total=len(items), checked_at=checked.isoformat())
    def manual(reason="order_needs_manager", note=""):
        return {}, reason, note or f"Заказ №{number}. Статус 1С — {status or 'не указан'}.", basis

    if (status in HOLD or detail.returns or detail.refunded > 0
            or detail.payment.strip().casefold() in UNPAID):
        return manual()
    if status in SHIPPED:
        if detail.tracking.strip():
            return dict(tracking=detail.tracking.strip(), order_no=number, source="1C",
                        at=checked.isoformat()), "", "", basis
        return manual("missing_tracking")
    if status in READY:
        key = "order_ready"
    elif status not in cfg.order_work_statuses:
        return manual()
    elif not valid:
        return manual("order_status_unknown")
    elif all(complete):
        key = "order_ready"
    else:
        age = (checked.astimezone(KST).date() - detail.date.date()).days
        if age < 0:
            return manual("order_status_unknown")
        if age > cfg.order_delay_days:
            return manual("order_delayed", f"Заказ №{number}. Принято {count} из {len(items)}.")
        if any(x.received_qty > 0 for x in items):
            key = "order_partial"
        else:
            key = "order_processing"
    groups = []
    if key == "order_partial":
        groups = [[], []]
        for x, name, done in zip(items, item_names(items), complete, strict=True):
            groups[0 if done else 1].append(dict(part_no=x.part.strip(), description=name))
    return dict(key=key, order_no=number, groups=groups), "", "", basis


async def fresh_orders(snapshot, conversation_id):
    if not conversation_id or not (
        snapshot.get("stale") or snapshot.get("error") or snapshot.get("status") in ("unavailable", "pending")
    ):
        return snapshot
    try:
        async with asyncio.timeout(TIMEOUT):
            while True:
                result = await refresh_customer(conversation_id, force=True)
                if not result or not result.get("refreshing"):
                    break
                await asyncio.sleep(.3)
        if result and not (result.get("error") or result.get("stale") or result.get("status") == "pending"):
            return result
    except (TimeoutError, HTTPException, OneCError, OSError, ValueError):
        pass
    return {**snapshot, "error": "unavailable"}


async def resolve(ctx, cfg, features, delay):
    snapshot = await fresh_orders(ctx["orders"], ctx.get("conversation_id"))
    order, number, reason, note = choose_order(
        snapshot, features["orders"], ctx["manual"], wording=features.get("wording", ""),
        days=cfg.order_lookup_days,
    )
    if reason or delay:
        return {}, reason, note, {}
    facts, reason = as_tracking(order, number, snapshot)
    if reason == "order_needs_manager":
        status = "Отменён" if order.get("cancelled") else "Полный возврат"
        return {}, reason, f"Заказ №{number}. Статус 1С — {status}.", {}
    if facts or not cfg.order_status_enabled:
        return facts, reason, "", {}
    try:
        async with asyncio.timeout(TIMEOUT):
            invoice = await invoice_id(order)
            if not invoice:
                return {}, "order_status_unknown", "", {}
            detail = await fetch_detail(invoice)
            if str(detail.id) != invoice or (order.get("number_1c") and not same_invoice(order, detail)):
                return {}, "order_status_unknown", "", {}
            return await asyncio.to_thread(receipt, detail, cfg, number, now())
    except (TimeoutError, HTTPException, OneCError, OSError, ValueError):
        return {}, "order_status_unknown", "", {}
