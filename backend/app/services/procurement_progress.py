"""Whole-invoice coverage across all vendors, independent of the current selection."""

from collections import defaultdict
from decimal import Decimal

from pydantic import BaseModel
from sqlalchemy import text

REORDER = "Нужна дозакупка"
CLOSED_STATUSES = {"Отправлен", "Доставлен", "Упакован", "Готов к отправке"}
BLOCKED_STATUSES = CLOSED_STATUSES | {
    "Ожидаем доплату", "На удержании", "Отменён", "Отменен", "Отменить", "Отмена"
}


class SupplyItem(BaseModel):
    part: str
    kind: str
    kind_name: str
    qty: Decimal
    received_qty: Decimal


class Progress(BaseModel):
    status: str
    total: int
    reserved: int
    sent: int
    received: int
    free: int


def invoice_lines(order):
    # 1C supplies no stable line IDs. Fold repeats by invoice, article and type,
    # independent of display order. Different types may share the same part number.
    blocked = ""
    if getattr(order, "closed", False) or order.status in CLOSED_STATUSES:
        blocked = "Заказ закрыт или подготовлен к отправке"
    elif order.status in BLOCKED_STATUSES:
        blocked = order.status
    elif getattr(order, "receipt_status", "ok") != "ok":
        blocked = "Нет данных о приёмке из 1С"
    result = {}
    items = order.items if hasattr(order, "items") else order.supply_items
    for item in items:
        part, kind = item.part.strip().upper(), (item.kind_name or item.kind).strip().upper()
        line = result.setdefault(
            (part, kind),
            dict(
                invoice=order.id,
                number=order.number,
                part=part,
                kind=kind,
                type_code=item.kind.strip(),
                name=getattr(item, "description", "").strip() or part,
                qty=0,
                onec=0,
                blocked=blocked,
                price=None,
            ),
        )
        # A legacy allocation key cannot separate identical article/name
        # pairs with distinct 1C codes. Never allocate their combined quantity.
        if line["type_code"] != item.kind.strip():
            line["type_code"] = ""
        line["qty"] += int(item.qty)
        line["onec"] += int(item.received_qty or 0)
        if not part or item.qty <= 0 or item.qty != int(item.qty):
            line["blocked"] = "Проверьте артикул и количество в 1С"
        if (
            item.received_qty is None
            or item.received_qty < 0
            or item.received_qty != int(item.received_qty)
        ):
            line["blocked"] = "Проверьте приёмку в 1С"
    return result


def allocation_histories(db, invoices, exclude=0):
    result = {invoice: defaultdict(list) for invoice in invoices}
    if not result:
        return result
    for record in db.execute(
        text("""
        SELECT l.invoice,l.part,l.kind,l.asked,l.promised,l.refused,l.received,r.id,r.stage,
               r.supplier_id,s.name AS supplier
        FROM supply_line l JOIN supply_request r ON r.id=l.request_id
        JOIN supply_supplier s ON s.id=r.supplier_id
        WHERE l.invoice=ANY(:invoices) AND r.stage<>'cancelled' AND r.id<>:exclude ORDER BY r.id DESC
    """),
        {"invoices": list(result), "exclude": exclude},
    ):
        row = dict(record._mapping)
        result[row.pop("invoice")][row["part"], row["kind"]].append(row)
    return result


def allocation_history(db, invoice, exclude=0):
    return allocation_histories(db, [invoice], exclude)[invoice]


def availability(line, history):
    reserved = received = waiting = pending = 0
    declined = set()
    for entry in history:
        if entry["stage"] == "draft":
            reserved += entry["asked"]
            continue
        received += entry["received"]
        waiting += entry["promised"] - entry["received"]
        pending += entry["asked"] - entry["promised"] - entry["refused"]
        if entry["refused"]:
            declined.add(entry["supplier_id"])
    # Both systems can record the same physical receipt.
    delivered = max(received, line["onec"])
    return dict(
        **line,
        history=history,
        reserved=reserved,
        received=delivered,
        waiting=waiting,
        pending=pending,
        declined=sorted(declined),
        free=max(0, line["qty"] - reserved - delivered - pending - waiting),
    )


def summarize(lines, history):
    if not lines:
        return None
    total = sent = reserved = received = free = 0
    retry = False
    for key, line in lines.items():
        state = availability(line, history.get(key, []))
        need = line["qty"]
        if not line["type_code"] or need <= 0 or line["blocked"].startswith("Проверьте"):
            return None
        # A surplus of one article never covers a shortage of another.
        arrived = min(need, state["received"])
        outstanding = min(need - arrived, state["pending"] + state["waiting"])
        total += need
        received += arrived
        sent += outstanding
        reserved += min(need - arrived - outstanding, state["reserved"])
        free += state["free"]
        retry |= bool(state["free"] and state["declined"])
    if received == total:
        label = "Получен"
    elif retry:
        label = REORDER
    elif free:
        label = "К закупке" if free == total else "Частично распределён"
    elif reserved:
        label = "В черновиках"
    elif received:
        label = "Частично получен"
    else:
        label = "Ждём товары"
    return Progress(
        status=label, total=total, sent=sent, received=received, reserved=reserved, free=free
    )


def attach_progress(db, orders):
    # Older 1C extensions only include item quantities on the detail endpoint.
    pending = []
    for order in orders:
        order.procurement = None
        if getattr(order, "items", None) or order.supply_items:
            pending.append(order)
    histories = allocation_histories(db, [order.id for order in pending])
    for order in pending:
        lines = invoice_lines(order)
        history = histories[order.id]
        if history or (not getattr(order, "closed", False) and order.status == "Заказ принят"):
            order.procurement = summarize(lines, history)
