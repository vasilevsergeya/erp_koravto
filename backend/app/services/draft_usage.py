"""Per-task counters for requests issued while assembling a draft, including retries."""

from contextvars import ContextVar
from dataclasses import dataclass


@dataclass
class DraftUsage:
    draft_id: str
    requests: int = 0
    pauses: int = 0
    skipped: bool = False

    def summary(self):
        return {"mobis_requests": self.requests, "mobis_pauses": self.pauses,
                "mobis_skipped": self.skipped}


current_usage: ContextVar[DraftUsage | None] = ContextVar("draft_usage", default=None)
