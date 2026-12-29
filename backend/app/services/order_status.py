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
from app.services.order_numbers import (
    customer_number,
    display_number,
    matches_reference,
    number_key,
)
from app.services.parts_pricing import CATALOG
from app.services.reply_text import QUANTITY_OR_DATE
from app.services.shipment_reply import tracking_fields

TIMEOUT = 15
KST = ZoneInfo("Asia/Seoul")
HOLD = {"Отменён", "Отменен", "Отмена", "Отменить", "На удержании", "Ожидаем доплату"}
SHIPPED = {"Отправлен", "Доставлен"}
READY = {"Упакован", "Готов к отправке"}
UNPAID = {"не оплачен", "не оплачено", "неоплачен", "неоплачено", "unpaid", "not paid", "pending"}


def manager_number(number):
    return "№" + display_number(number)


def order_date(order):
    try:
        return date.fromisoformat(order.get("date") or "")
    except (ValueError, TypeError):
        return None


def choose_order(snapshot, requested, manual=(), *, wording="", days=90, implicit=None):
    """Do not fall back to another invoice when an explicit identifier fails."""
    labels = {
        "number_1c": r"(?:1[cс]|onec)\s*(?:order|заказ|номер|number)?",
        "sales_channel_number": r"(?:sales channel|канал[а]? продаж)\s*(?:order|номер|number)?",
    }
    typed = [
        (field, n)
        for field, label in labels.items()
        for n in re.findall(label + r"\s*[#№:]?\s*([A-ZА-ЯЁ0-9-]*\d[A-ZА-ЯЁ0-9-]*)", wording, re.I)
    ]
    projects = set(re.findall(r"(?<!\w)(fuelparts|korean[.]parts)(?!\w)", wording.casefold()))
    if snapshot.get("error") or snapshot.get("stale") or snapshot.get("status") == "unavailable":
        return None, "", "onec_stale" if snapshot.get("stale") else "onec_unavailable", ""
    if snapshot.get("status") == "multiple" or len(snapshot.get("clients", [])) > 1:
        return None, "", "ambiguous_order", ""
    if snapshot.get("status") != "matched":
        return None, "", "missing_order", ""
    references = set(typed)
    typed_values = {number_key(number) for _, number in typed}
    references.update(("number", n) for n in requested if number_key(n) not in typed_values)
    # Unknown formats must never fall through to a different, implicit order.
    # Treat longer, hyphenated and alphanumeric references as exact website IDs.
    if not references:
        named = re.finditer(
            r"(?:\b(?:order|заказ|pedido|commande)\s*(?:(?P<label>no\.?|number|номер|nº)\s*)?"
            r"(?::\s*)?(?:(?P<sign>[#№])\s*)?|(?P<bare>[#№])\s*)"
            r"(?<![A-Z0-9])(?P<number>(?=[A-Z0-9_-]*\d)[A-Z0-9][A-Z0-9_-]*)", wording, re.I,
        )
        for match in named:
            number = match["number"]
            explicit = match["label"] or match["sign"] or match["bare"]
            if not explicit and number.isdigit() and QUANTITY_OR_DATE.match(wording, match.end()):
                continue
            references.add(("number", number))
    named_references = bool(references)
    if not named_references:
        references.update(("number", n) for n in manual if n)
    orders = [o for c in snapshot.get("clients", []) for o in c.get("orders", [])
              if not projects or str(o.get("project", "")).casefold() in projects]
    if references:
        keys = {(field, number_key(value)) for field, value in references}
        matches = [o for o in orders if any(matches_reference(o, *ref) for ref in keys)]
        if named_references and len(matches) == 1 and not all(
            matches_reference(matches[0], *ref) for ref in keys
        ):
            return None, "", "missing_order", ""
    else:
        today = now().astimezone(KST).date()
        matches = [o for o in orders if not o.get("cancelled") and not o.get("fully_returned")
                   and (day := order_date(o)) and 0 <= (today - day).days < days]
        if implicit is not None:
            implicit.extend(matches)
    if not matches:
        return None, "", "missing_order", ""
    if len(matches) > 1:
        choices = [f'{manager_number(customer_number(o))} ({o.get("date") or "без даты"})'
                  for o in matches]
        return None, "", "ambiguous_order", "Уточните заказ. " + ", ".join(choices)
    order = matches[0]
    number = customer_number(order)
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
    if order.get("sales_channel_number") and number_key(order["sales_channel_number"]) != number_key(row.channel):
        return False
    if order.get("number_1c"):
        return order["number_1c"].strip() == row.number.strip()
    return order["number"].strip() == row.number.strip() or bool(
        number_key(row.channel) and number_key(order["number"]) == number_key(row.channel)
    )


async def invoice_id(order):
    from app.api.onec_orders import parse_page

    if order.get("order_id"):
        return str(UUID(order["order_id"]))
    # The legacy contact response can contain the 1C number but no invoice UUID.
    if not (order_date(order) and order.get("project") and order.get("number_1c")):
        return None
    params = dict(q=order["number_1c"].strip(), page=1, page_size=100)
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
    number = display_number(detail.channel) or number
    status = detail.status.strip()
    items = detail.items
    valid = (detail.receipt_status == "ok" and not detail.extra_received and bool(items)
             and all(x.part.strip() and x.qty > 0 and x.received_qty is not None
                     and x.qty == int(x.qty) and x.received_qty >= 0
                     and x.received_qty == int(x.received_qty) for x in items))
    complete = [x.received_qty >= x.qty for x in items] if valid else []
    count = sum(complete) if valid else None
    basis = dict(number=number, status=status, received=count, total=len(items), checked_at=checked.isoformat())
    def manual(reason="order_needs_manager", note=""):
        return {}, reason, note or f"Заказ {manager_number(number)}. Статус 1С — {status or 'не указан'}.", basis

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
            return manual("order_delayed", f"Заказ {manager_number(number)}. Принято {count} из {len(items)}.")
        if any(x.received_qty > 0 for x in items):
            key = "order_partial"
        else:
            key = "order_processing"
    groups: list[list[dict[str, str]]] = []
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


async def checked_card(order):
    invoice = await invoice_id(order)
    if not invoice:
        raise ValueError("Unverified invoice")
    detail = await fetch_detail(invoice)
    if (not detail or str(detail.id) != invoice
            or (order.get("number_1c") and not same_invoice(order, detail))):
        raise ValueError("Unverified invoice")
    return detail


async def eligible_legacy(orders):
    """Where the contact API omits eligibility flags, check the exact invoice before guessing."""
    choices, details = [], {}
    for order in orders:
        if "cancelled" not in order or "fully_returned" not in order:
            detail = await checked_card(order)
            if detail.status.strip() in {"Отменён", "Отменен", "Отмена", "Отменить"}:
                continue
            if detail.amount > 0 and detail.refunded >= detail.amount:
                continue
            details[id(order)] = detail
        choices.append(order)
    return choices, details


async def add_delivery(ctx, cfg, facts, order, detail):
    if not facts.get("tracking"):
        return
    tracking = facts["tracking"].strip()
    invoice = str(detail.id) if detail else order.get("order_id")
    carrier = detail.carrier if detail else order.get("carrier", "")
    lookup = ctx.get("shipment_lookup")
    local = await asyncio.to_thread(lookup, tracking, invoice) if lookup else ("", None)
    facts.update(tracking_fields(tracking, cfg, carrier=carrier, shipped=order.get("shipped_at"), local=local))


async def resolve(ctx, cfg, features, delay):
    snapshot = await fresh_orders(ctx["orders"], ctx.get("conversation_id"))
    implicit = []
    order, number, reason, note = choose_order(
        snapshot, features["orders"], ctx["manual"], wording=features.get("wording", ""),
        days=cfg.order_lookup_days, implicit=implicit,
    )
    if reason and not implicit:
        return {}, reason, note, {}
    try:
        async with asyncio.timeout(TIMEOUT):
            detail = None
            if implicit:
                choices, details = await eligible_legacy(implicit)
                if len(choices) != len(implicit):
                    order, number, reason, note = choose_order(
                        {**snapshot, "clients": [{"orders": choices}]}, [], days=cfg.order_lookup_days,
                    )
                if reason:
                    return {}, reason, note, {}
                detail = details.get(id(order))
                if detail and (detail.returns or detail.refunded > 0 or detail.status.strip() in HOLD):
                    return {}, "order_needs_manager", f"Заказ {manager_number(number)}. Статус 1С — {detail.status}.", {}
            facts, reason = as_tracking(order, number, snapshot)
            if reason == "order_needs_manager":
                status = "Отменён" if order.get("cancelled") else "Полный возврат"
                return {}, reason, f"Заказ {manager_number(number)}. Статус 1С — {status}.", {}
            # The delay policy still escalates. Keep a verified tracking fact for the
            # manager, but never render a normal unshipped reply to a complaint.
            if facts or delay or not cfg.order_status_enabled:
                await add_delivery(ctx, cfg, facts, order, detail)
                return facts, reason, "", {}
            if detail is None:
                detail = await checked_card(order)
            resolved = await asyncio.to_thread(receipt, detail, cfg, number, now())
            await add_delivery(ctx, cfg, resolved[0], order, detail)
            return resolved
    except (TimeoutError, HTTPException, OneCError, OSError, ValueError):
        return {}, "order_status_unknown", "", {}
