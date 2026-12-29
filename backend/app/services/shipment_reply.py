"""Private evidence for T19. No network calls, new status requests or document writes."""
import re
from datetime import date, datetime
from urllib.parse import quote
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.core.db import SessionLocal
from app.fedex.model import FedexDocument
from app.models import EmsDocument, now
from app.services.delivery import ShipmentStatus
from app.services.delivery_history import ShipmentStatusChange
from app.services.order_numbers import customer_number, number_key

KST = ZoneInfo("Asia/Seoul")
MONTHS = "January February March April May June July August September October November December".split()


def shipment_evidence(db, tracking, invoice_id):
    """Only use a single matching document. A booking, poll, exception or delivery is not dispatch."""
    query = select(ShipmentStatus.document_id).where(ShipmentStatus.tracking == tracking.upper())
    if invoice_id:
        query = query.where(ShipmentStatus.invoice_id == str(invoice_id).lower())
    docs = db.scalars(query.limit(2)).all()
    if len(docs) != 1:
        return "", None
    document = docs[0]
    carrier = ""
    if db.scalar(select(FedexDocument.id).where(FedexDocument.id == document)):
        carrier = "FedEx"
    elif db.scalar(select(EmsDocument.id).where(EmsDocument.id == document)):
        carrier = "EMS"
    history = ShipmentStatusChange
    first = db.scalar(select(history).where(
        history.document_id == document,
        history.status.not_in(("pending", "created", "unknown")),
    ).order_by(history.position).limit(1))
    if first and first.event_at and first.status in ("accepted", "in_transit"):
        return carrier, first.event_at.astimezone(KST).date()
    return carrier, None


def local_shipment(tracking, invoice_id):
    with SessionLocal() as db:
        return shipment_evidence(db, tracking, invoice_id)


def tracking_fields(tracking, cfg, *, carrier="", shipped=None, local=("", None)):
    raw = (carrier or local[0]).strip().lower()
    service = {"fedex": "FedEx", "ems": "EMS", "ems premium": "EMS"}.get(raw, "")
    if not raw:
        if re.fullmatch(r"[0-9]{12}", tracking):
            service = "FedEx"
        elif re.fullmatch(r"[A-Z]{2}[0-9]{9}KR", tracking.upper()):
            service = "EMS"
    if service and local[0] and local[0] != service:
        # Conflicting sources cannot establish a click target or a shipment date.
        return {"carrier": "", "tracking_link": "", "ship_date": ""}
    link = ""
    if service:
        fmt = cfg.fedex_tracking_link if service == "FedEx" else cfg.ems_tracking_link
        link = fmt.replace("{номер}", quote(tracking, safe=""))
    today = now().astimezone(KST).date()
    day = local[1] or shipped
    if isinstance(day, str):
        try:
            day = datetime.fromisoformat(day)
        except ValueError:
            day = None
    if isinstance(day, datetime):
        day = (day.astimezone(KST) if day.tzinfo else day).date()
    stamp = ""
    if isinstance(day, date) and day <= today:
        stamp = f"{MONTHS[day.month - 1]} {day.day}" + (f", {day.year}" if day.year != today.year else "")
    return {"carrier": service, "tracking_link": link, "ship_date": stamp}


def manual_shipment(db, snapshot, values, cfg):
    """Use only the manager's exact, customer-bound order/track pair for optional evidence."""
    tracking = values.get("tracking", "").strip()
    matches = [
        order for client in snapshot.get("clients", []) for order in client.get("orders", [])
        if snapshot.get("status") == "matched" and not snapshot.get("stale")
        and order.get("shipping_number", "").strip() == tracking
        and number_key(customer_number(order)) == number_key(values.get("order_no"))
    ]
    order = matches[0] if len(matches) == 1 else {}
    local = shipment_evidence(db, tracking, order.get("order_id")) if order else ("", None)
    return tracking_fields(tracking, cfg, carrier=order.get("carrier", ""), shipped=order.get("shipped_at"), local=local)
