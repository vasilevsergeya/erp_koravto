"""Common carrier result. No shipment addresses or raw API responses are persisted."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class DeliveryEvent:
    status: str
    event_at: datetime | None = None
