"""Read-only shipment tracking for confirmed ERP documents, including earlier issues."""

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert

from app.core.db import SessionLocal
from app.ems import registration_mode
from app.ems.delivery import fetch_ems
from app.ems.koreapost import POSTPAID
from app.fedex.delivery import fetch_fedex
from app.fedex.model import FedexDocument
from app.models import EmsDocument, now
from app.services.delivery import FINAL, LABELS, ShipmentStatus
from app.services.delivery_types import DeliveryEvent

log = logging.getLogger("crm")
CREATED_INTERVAL = timedelta(minutes=15)
INTERVAL = timedelta(hours=2)
LEASE = timedelta(minutes=10)


@dataclass(frozen=True)
class Check:
    document_id: str
    tracking: str
    issued: datetime
    archived: bool
    lease: datetime


def claim(db, carrier: str, at: datetime) -> list[Check]:
    """The same query picks up newly issued and pre-existing labels."""
    if carrier == "ems":
        ems = EmsDocument
        number = ems.receipt["tracking"].as_string()
        stmt = (
            select(
                ems.id,
                ems.invoice_id,
                number,
                ems.created_at,
                ems.receipt["replaced_by"].as_string().is_not(None),
            )
            .outerjoin(ShipmentStatus, ShipmentStatus.document_id == ems.id)
            .where(
                ems.mode == "production",
                ems.state.in_(("saving", "ready")),
                ems.receipt["prcpaymethcd"].as_string() == POSTPAID,
                number.regexp_match(r"^(EG|UP)[0-9]{9}KR$"),
            )
        )
        limit, created = 12, ems.created_at
    elif carrier == "fedex":
        fedex = FedexDocument
        # A local cancellation on reissue does not cancel the shipment at FedEx.
        stmt = (
            select(
                fedex.id,
                fedex.invoice_id,
                fedex.tracking,
                fedex.created_at,
                fedex.state == "cancelled",
            )
            .outerjoin(ShipmentStatus, ShipmentStatus.document_id == fedex.id)
            .where(
                fedex.state.in_(("saving", "ready", "cancelled")),
                fedex.tracking.regexp_match(r"^[0-9]{12}$"),
            )
        )
        limit, created = 30, fedex.created_at
    else:
        raise ValueError("Unknown carrier")
    rows = db.execute(
        stmt.where(
            or_(
                ShipmentStatus.document_id.is_(None),
                ShipmentStatus.next_check <= at,
            )
        )
        .order_by(
            ShipmentStatus.next_check.asc().nulls_first(),  # Unseen numbers first.
            created,
        )
        .limit(limit)
    ).all()
    if not rows:
        return []
    lease = at + LEASE
    # Claim in one short transaction even if two API instances overlap. A slower
    # request cannot overwrite the result of a newer claim.
    upsert = (
        insert(ShipmentStatus)
        .values(
            [
                dict(document_id=ident, invoice_id=invoice, tracking=track, next_check=lease)
                for ident, invoice, track, _, _ in rows
            ]
        )
        .on_conflict_do_update(
            index_elements=[ShipmentStatus.document_id],
            set_={"next_check": lease},
            where=ShipmentStatus.next_check <= at,
        )
        .returning(ShipmentStatus.document_id)
    )
    claimed = set(db.scalars(upsert))
    db.commit()
    return [
        Check(ident, track, issued, archived, lease)
        for ident, _, track, issued, archived in rows
        if ident in claimed
    ]


def record(db, check: Check, event: DeliveryEvent | None, at: datetime, *, failed=False):
    row = db.scalar(
        select(ShipmentStatus)
        .where(
            ShipmentStatus.document_id == check.document_id,
            ShipmentStatus.tracking == check.tracking,
            ShipmentStatus.next_check == check.lease,
        )
        .with_for_update()
    )
    if not row:
        return
    if event and event.event_at:
        # Some carriers reuse numbers. Never close a new label on a historical scan.
        issued = check.issued if check.issued.tzinfo else check.issued.replace(tzinfo=UTC)
        previous = row.event_at
        if previous and not previous.tzinfo:
            previous = previous.replace(tzinfo=UTC)
        if event.event_at < issued - timedelta(days=1) or (previous and event.event_at < previous):
            failed = True
    if event and (
        event.status not in LABELS
        or (
            event.status in ("unknown", "created")
            and row.status not in ("pending", "created", "unknown")
        )
    ):
        failed = True
    if event is None and row.status not in ("created", "pending"):
        failed = True
    if failed:
        # A transport/parse error or a disappearing scan is not a shipment event.
        row.failures = min(row.failures + 1, 10)
        delay = min(INTERVAL, timedelta(minutes=15 * 2 ** (row.failures - 1)))
    else:
        row.checked_at, row.failures = at, 0
        row.status = event.status if event else "created"
        row.event_at = event.event_at if event else None
        delay = CREATED_INTERVAL if row.status == "created" else INTERVAL
    if check.archived and row.status in ("pending", "created"):
        delay = timedelta(days=1)
    row.next_check = None if row.status in FINAL else at + delay


def poll(carrier: str):
    with SessionLocal() as db:
        checks = claim(db, carrier, now())
    if not checks:
        return
    numbers = list(dict.fromkeys(check.tracking for check in checks))
    results: dict[str, DeliveryEvent | None] = {}
    if carrier == "fedex":
        try:
            results = fetch_fedex(numbers)
        except Exception:
            log.warning("FedEx status check unavailable")
    else:
        for number in numbers:
            try:
                results[number] = fetch_ems(number)
            except Exception:
                log.warning("EMS status check unavailable")
    with SessionLocal() as db:
        for check in checks:
            record(
                db, check, results.get(check.tracking), now(), failed=check.tracking not in results
            )
        db.commit()


async def delivery_loop(carrier: str):
    while True:
        try:
            if carrier != "ems" or registration_mode() == "production":
                await asyncio.to_thread(poll, carrier)
        except Exception:
            log.warning("Shipment status refresh failed for %s", carrier)
        await asyncio.sleep(60)
