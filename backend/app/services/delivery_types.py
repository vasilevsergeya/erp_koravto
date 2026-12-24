"""Common carrier result. No shipment addresses or raw API responses are persisted."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True)
class DeliveryScan:
    status: str
    event_at: datetime | None


def status_changes(scans: Iterable[DeliveryScan]) -> tuple[DeliveryScan, ...]:
    """Keep the first scan of each run, including returns to an earlier status."""
    changes: list[DeliveryScan] = []
    for scan in scans:
        if scan.status != "unknown" and (not changes or changes[-1].status != scan.status):
            changes.append(scan)
    return tuple(changes)


@dataclass(frozen=True)
class DeliveryEvent:
    status: str
    event_at: datetime | None = None
    # Optional evidence in carrier order, oldest first. The summary remains authoritative.
    scans: tuple[DeliveryScan, ...] = field(default=(), compare=False, repr=False)
