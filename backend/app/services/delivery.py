"""Last known carrier state, independent of both label storage and 1C sync."""

import re
from collections.abc import Iterable
from datetime import datetime

from sqlalchemy import DateTime, String, select
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, SessionLocal

LABELS = {
    "pending": "Ожидаем данные",
    "created": "Квитанция создана",
    "accepted": "Принято",
    "in_transit": "В пути",
    "customs": "На таможне",
    "out_for_delivery": "У курьера",
    "pickup": "Готово к выдаче",
    "exception": "Проблема доставки",
    "delivered": "Доставлено",
    "returned": "Возвращено",
    "cancelled": "Отменено перевозчиком",
    "unknown": "Статус уточняется",
}
FINAL = {"delivered", "returned", "cancelled"}


class ShipmentStatus(Base):
    __tablename__ = "shipment_statuses"

    document_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    invoice_id: Mapped[str] = mapped_column(String(36))
    tracking: Mapped[str] = mapped_column(String(13), index=True)
    status: Mapped[str] = mapped_column(String(24), default="pending")
    event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failures: Mapped[int] = mapped_column(default=0)
    # A null deadline means a confirmed terminal event. In-flight requests use
    # a short lease here, so a process restart never loses a pending lookup.
    next_check: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


def present(row: ShipmentStatus | None = None, document_id: str | None = None) -> dict:
    status = row.status if row else "pending"
    return {
        "document_id": row.document_id if row else document_id,
        "status": status,
        "label": LABELS.get(status, LABELS["unknown"]),
        "checked_at": row.checked_at if row else None,
        "event_at": row.event_at if row else None,
        "unavailable": bool(row and row.failures),
    }


class DeliveryLookup:
    """One local read per page. Never send numbers received from 1C to carriers."""

    def __init__(self, db, numbers: Iterable[str]):
        self.by_number: dict[str, list[ShipmentStatus]] = {}
        wanted = {
            n.strip().upper()
            for n in numbers
            if n and re.fullmatch(r"[0-9]{12}|(?:EG|UP)[0-9]{9}KR", n.strip().upper())
        }
        if wanted:
            for (row,) in db.execute(
                select(ShipmentStatus).where(ShipmentStatus.tracking.in_(wanted))
            ):
                self.by_number.setdefault(row.tracking, []).append(row)

    def get(self, invoice_id, number: str, *, issued: str | None = None) -> dict | None:
        if not number:
            return None
        rows = self.by_number.get(number.strip().upper(), [])
        if invoice_id:
            rows = [r for r in rows if r.invoice_id == str(invoice_id).lower()]
        if issued:
            rows = [r for r in rows if r.document_id == issued]
        if len(rows) == 1:
            return present(rows[0])
        return present(document_id=issued) if issued else None


def current_delivery(db, ident, number):
    return DeliveryLookup(db, [number]).get(ident, number)


def attach_customers(db, snapshots):
    # Work on copies. ORM snapshots also feed order counts and draft generation.
    clients = [
        client
        for snap in snapshots
        for key in ("clients", "candidates")
        for client in snap.get(key, [])
    ]
    lookup = DeliveryLookup(
        db,
        (
            order.get("shipping_number", "")
            for client in clients
            for order in client.get("orders", [])
        ),
    )

    def enrich(client):
        if not client.get("orders"):
            return client
        orders = []
        for order in client["orders"]:
            delivery = lookup.get(order.get("order_id"), order.get("shipping_number", ""))
            orders.append({**order, "delivery": delivery} if delivery else order)
        return {**client, "orders": orders}

    for snap in snapshots:
        for key in ("clients", "candidates"):
            if key in snap:
                snap[key] = [enrich(client) for client in snap[key]]


def customer_delivery(result):
    with SessionLocal() as db:
        attach_customers(db, [result])
    return result
