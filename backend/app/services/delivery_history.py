"""Shipment status transitions, ordered per issued document even without scan times."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import DateTime, ForeignKey, String, insert, literal, select
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core.db import Base
from app.services.delivery import FINAL, LABELS, ShipmentStatus
from app.services.delivery_types import DeliveryEvent, DeliveryScan


class ShipmentStatusChange(Base):
    __tablename__ = "shipment_status_history"

    document_id: Mapped[str] = mapped_column(
        ForeignKey("shipment_statuses.document_id"), primary_key=True
    )
    # Negative positions allow a later carrier response to fill in earlier scans
    # before the rollout snapshot without rewriting any recorded change.
    position: Mapped[int] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(String(24))
    event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    source: Mapped[str] = mapped_column(String(12))


def seed_history(connection: Connection) -> None:
    """Run under the API migration lock. A failed check is not a transition."""
    current, history = ShipmentStatus, ShipmentStatusChange
    missing = select(
        current.document_id, literal(0), current.status, current.event_at,
        current.checked_at, literal("snapshot"),
    ).where(
        current.status != "pending",
        current.checked_at.is_not(None),
        ~select(history.position).where(history.document_id == current.document_id).exists(),
    )
    connection.execute(insert(history).from_select(
        ["document_id", "position", "status", "event_at", "checked_at", "source"], missing
    ))


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _anchor(saved: Sequence[ShipmentStatusChange], scans: Sequence[DeliveryScan]) -> int | None:
    """Find the last saved transition in a repeated, possibly partial scan list.

    EMS may omit reliable time zones. Prefer the longest matching sequence there,
    breaking ties towards the end so we don't replay an ambiguous loop.
    """
    last = saved[-1]
    matches = []
    for index, scan in enumerate(scans):
        if scan.status != last.status:
            continue
        exact = bool(scan.event_at and last.event_at and scan.event_at == _utc(last.event_at))
        if not exact and scan.event_at and scan.event_at > _utc(last.checked_at):
            continue
        length = 1
        while length < len(saved) and length <= index:
            if saved[-1 - length].status != scans[index - length].status:
                break
            length += 1
        matches.append((exact, length, index))
    return max(matches)[2] if matches else None


def _scans(event: DeliveryEvent | None, issued: datetime, at: datetime) -> list[DeliveryScan]:
    if not event or event.status in ("created", "unknown"):
        return []
    earliest = _utc(issued) - timedelta(days=1)
    latest = event.event_at or at
    result: list[DeliveryScan] = []
    for i, scan in enumerate(event.scans):
        if scan.event_at and not earliest <= scan.event_at <= latest:
            continue
        if scan.status in FINAL and (scan.status != event.status or i < len(event.scans) - 1):
            # A different final event can belong to a prior use of the number.
            result.clear()
            continue
        if scan.status not in LABELS or scan.status in ("pending", "unknown"):
            continue
        if result and (scan.status == result[-1].status or scan.status == "created"):
            continue
        result.append(scan)
    return result


def record_history(
    db: Session, row: ShipmentStatus, event: DeliveryEvent | None, issued: datetime, at: datetime
) -> None:
    """Called with the status row locked, after validating the result and lease."""
    status = event.status if event else "created"
    scans = _scans(event, issued, at)
    if not scans and status == row.status:
        return
    change = ShipmentStatusChange
    saved = db.scalars(
        select(change).where(change.document_id == row.document_id).order_by(change.position)
    ).all()

    def add(position: int, scan: DeliveryScan, source: str) -> None:
        db.add(change(
            document_id=row.document_id, position=position, status=scan.status,
            event_at=scan.event_at, checked_at=at, source=source,
        ))

    if saved and row.status not in ("created", "unknown") and scans:
        anchor = _anchor(saved, scans)
        if anchor is None or scans[-1].status != status:
            # Without overlap, only timed scans after the previous successful
            # check are provably new. Always retain the validated current status.
            cutoff = _utc(row.checked_at or saved[-1].checked_at)
            scans = [s for s in scans if s.event_at and s.event_at > cutoff]
        else:
            if len(saved) == 1 and saved[0].source == "snapshot":
                for pos, scan in enumerate(scans[:anchor], start=-anchor):
                    add(pos, scan, "carrier")
            scans = scans[anchor + 1:]
            # A carrier may drop the first scan of a repeated status from its
            # feed. Never replay a dated transition older than the saved one.
            if saved[-1].event_at:
                since = _utc(saved[-1].event_at)
                scans = [s for s in scans if not s.event_at or s.event_at >= since]

    position = saved[-1].position + 1 if saved else 0
    previous = row.status
    for scan in scans:
        if scan.status == previous or (scan.status == "created" and previous != "pending"):
            continue
        add(position, scan, "carrier")
        position += 1
        previous = scan.status
    if status != previous:
        add(position, DeliveryScan(status, event.event_at if event else None), "poll")
