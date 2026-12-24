"""Track confirmed shipments, skipping replaced labels without movement."""

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select, update
from sqlalchemy.dialects.postgresql import insert

from app.core.db import SessionLocal
from app.ems import registration_mode
from app.ems.delivery import fetch_ems
from app.ems.koreapost import POSTPAID
from app.fedex.delivery import fetch_fedex
from app.fedex.model import FedexDocument
from app.models import EmsDocument, now
from app.services.delivery import FINAL, LABELS, ShipmentStatus
from app.services.delivery_history import record_history
from app.services.delivery_types import DeliveryEvent

log = logging.getLogger("crm")
CREATED_INTERVAL = timedelta(minutes=15)
INTERVAL = timedelta(hours=2)
LEASE = timedelta(minutes=10)
NO_MOVEMENT = ("pending", "created")


@dataclass(frozen=True)
class Check:
    document_id: str
    tracking: str
    issued: datetime
    lease: datetime


def claim(db, carrier: str, at: datetime) -> list[Check]:
    """The same query picks up newly issued and pre-existing labels."""
    if carrier == "ems":
        ems = EmsDocument
        number = ems.receipt["tracking"].as_string()
        replaced = ems.receipt["replaced_by"].as_string().is_not(None)
        document_id = ems.id
        stmt = (
            select(
                ems.id,
                ems.invoice_id,
                number,
                ems.created_at,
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
        replaced = fedex.state == "cancelled"
        document_id = fedex.id
        stmt = (
            select(
                fedex.id,
                fedex.invoice_id,
                fedex.tracking,
                fedex.created_at,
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
    # Retire existing deadlines even when the replacement predates this release.
    # Keep the last known status and the original document in history.
    db.execute(
        update(ShipmentStatus)
        .where(
            ShipmentStatus.document_id == document_id,
            replaced,
            ShipmentStatus.status.in_(NO_MOVEMENT),
            ShipmentStatus.next_check.is_not(None),
        )
        .values(next_check=None)
    )
    rows = db.execute(
        stmt.where(
            # A missing outer-joined status also fails NOT IN. Never send an
            # untracked old number to a carrier, even for an initial lookup.
            or_(~replaced, ShipmentStatus.status.not_in(NO_MOVEMENT)),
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
        db.commit()
        return []
    lease = at + LEASE
    # Claim in one short transaction even if two API instances overlap. A slower
    # request cannot overwrite the result of a newer claim.
    upsert = (
        insert(ShipmentStatus)
        .values(
            [
                dict(document_id=ident, invoice_id=invoice, tracking=track, next_check=lease)
                for ident, invoice, track, _ in rows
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
        Check(ident, track, issued, lease)
        for ident, _, track, issued in rows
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
    if event:
        # Some carriers reuse numbers. Never close a new label on a historical scan.
        issued = check.issued if check.issued.tzinfo else check.issued.replace(tzinfo=UTC)
        # A destination scan may lack an offset, while the Korean acceptance
        # on the very same page identifies an earlier use of the number.
        latest = event.event_at or max(
            (s.event_at for s in event.scans if s.event_at), default=None
        )
        previous = row.event_at
        if previous and not previous.tzinfo:
            previous = previous.replace(tzinfo=UTC)
        if (latest and latest < issued - timedelta(days=1)) or (
            previous and event.event_at and event.event_at < previous
        ):
            failed = True
    if event and (
        event.status == "pending" or event.status not in LABELS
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
        record_history(db, row, event, check.issued, at)
        row.checked_at, row.failures = at, 0
        row.status = event.status if event else "created"
        row.event_at = event.event_at if event else None
        delay = CREATED_INTERVAL if row.status == "created" else INTERVAL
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
