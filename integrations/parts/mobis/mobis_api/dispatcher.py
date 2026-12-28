"""One rate budget and circuit breaker for all outbound catalogue traffic.

The MOBIS service runs a single event loop. There is no second queue in a
worker or in a health check. Both pauses and operator limits survive a restart.
"""
from __future__ import annotations

import asyncio
import math
import time
from collections import Counter, deque
from contextvars import ContextVar
from dataclasses import dataclass
from email.utils import parsedate_to_datetime

from .parser import (
    MobisBlockedError, MobisMaintenanceError, MobisRateLimitedError, MobisSourceError,
)

source: ContextVar[str] = ContextVar("mobis_source", default="onec")
# Only the fixed check on the private admin socket sets this value. Never
# derive it from a request header, a part number or a public API parameter.
manual_slot: ContextVar[int | None] = ContextVar("manual_slot", default=None)
PRIORITIES = {"onec": 0, "ai": 1, "bulk": 2, "service": 3}


DENIALS = ("blocked", "auth")


class Paused(MobisSourceError):
    """No request was sent. Never charge a proxy or retry this as a failure."""


def retry_seconds(value: str | None) -> float:
    if not value:
        return 0
    try:
        if value.strip().isascii() and value.strip().isdigit():
            return float(int(value))
        return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError, OverflowError, OSError):
        return 0


@dataclass(frozen=True)
class Limits:
    revision: int
    max_concurrent: int
    global_interval_seconds: float
    proxy_interval_seconds: float

    @classmethod
    def parse(cls, values):
        # The private socket is a separate trust boundary from the admin API.
        item = cls(**values)
        if type(item.revision) is not int or not 1 <= item.revision < 2**63:
            raise ValueError("revision")
        if type(item.max_concurrent) is not int or not 1 <= item.max_concurrent <= 20:
            raise ValueError("max_concurrent")
        for value, minimum in ((item.global_interval_seconds, .25), (item.proxy_interval_seconds, 1)):
            if type(value) not in (int, float) or not minimum <= value <= 10 or round(value, 2) != value:
                raise ValueError("interval")
        return item


class Dispatcher:
    def __init__(self, interval: float = 1.0, proxy_interval: float = 1.0):
        self.limits = Limits(1, 2, interval, proxy_interval)
        self.reason = ""
        self.paused_at = self.retry_at = None
        self.persist = None
        self._changed = asyncio.Event()
        self._waiting = {}
        self._active = set()
        self._starts = deque()
        self._failures = {}
        self._last_start = -math.inf
        self._seq = 0
        self._pending = Counter()

    def attach(self, db, rows):
        db.execute("""CREATE TABLE IF NOT EXISTS source_pause(
            id INTEGER PRIMARY KEY CHECK(id=1), reason TEXT NOT NULL, since REAL, retry_at REAL)""")
        saved = db.execute("SELECT reason,since,retry_at FROM source_pause WHERE id=1").fetchone()

        def persist(notify):
            with db:
                db.execute("INSERT OR REPLACE INTO source_pause VALUES(1,?,?,?)",
                           (self.reason, self.paused_at, self.retry_at))
                if notify:
                    db.execute("""INSERT INTO alerts(proxy,endpoint,reason,created)
                                  VALUES(0,'MOBIS',?,?)""", ("source_" + self.display_reason, self.paused_at))

        self.persist = persist
        if saved:
            self.reason, self.paused_at, self.retry_at = saved
        elif (not any(not r["reason"] for r in rows)
              and sum(r["last"] == "blocked" for r in rows) >= 3):
            # Migration from the per-proxy policy. Respect the existing denial
            # before starting recovery. No synthetic notification for old events.
            self.reason = "blocked"
            self.paused_at = max(r["last_at"] or 0 for r in rows) or time.time()
            persist(False)
        else:
            persist(False)

    @property
    def paused(self):
        if self.reason not in DENIALS and self.retry_at is not None and time.time() >= self.retry_at:
            self._clear()
        return bool(self.reason)

    @property
    def display_reason(self):
        return "blocked" if self.reason in DENIALS else self.reason

    @property
    def manual_check_allowed(self):
        if not self.paused:
            return True
        return (self.reason == "blocked"
                and (self.retry_at is None or self.retry_at <= time.time()))

    def permits(self, index):
        return not self.paused or (manual_slot.get() == index and self.manual_check_allowed)

    def _clear(self):
        self.reason = ""
        self.paused_at = self.retry_at = None
        self._failures.clear()
        if self.persist:
            self.persist(False)
        self._changed.set()

    def resume(self, data):
        if (self.reason not in DENIALS or data.get("confirmed") is not True
                or (self.retry_at is not None and time.time() < self.retry_at)
                or data.get("paused_at") != self.paused_at):
            return False
        self._clear()
        return True

    def pause(self, reason, seconds=None):
        now = time.time()
        deadline = now + seconds if seconds is not None else None
        if self.paused:
            if reason in DENIALS or self.reason in DENIALS:
                # A pending rate restriction and an explicit denial both apply.
                reason = "auth" if "auth" in (reason, self.reason) else "blocked"
                deadline = max(deadline or 0, self.retry_at or 0) or None
                if self.reason == reason and deadline == self.retry_at:
                    return
            elif deadline <= self.retry_at:
                return
        notify = not self.reason or self.reason != reason
        self.reason, self.paused_at, self.retry_at = reason, now, deadline
        self._changed.set()
        if self.persist:
            self.persist(notify)

    def individual_denial(self, error):
        # Only the managed pool can quarantine an endpoint durably. A standalone
        # client must still stop. Authentication and provider deadlines are shared.
        return (self.persist is not None and isinstance(error, MobisBlockedError)
                and not getattr(error, "authentication_required", False)
                and not getattr(error, "retry_after", 0))

    def observe(self, index, error, *, check=False):
        if self.individual_denial(error):
            # A probe of a known denied endpoint is not another failure of the
            # working pool. Independent failures during real work still count
            # towards the existing three-address circuit breaker.
            if not check:
                self._record_failure(index)
        elif isinstance(error, MobisBlockedError):
            reason = "auth" if getattr(error, "authentication_required", False) else "blocked"
            self.pause(reason, getattr(error, "retry_after", 0) or None)
        elif isinstance(error, MobisRateLimitedError):
            self.pause("rate", max(300, getattr(error, "retry_after", 0)))
        elif isinstance(error, MobisMaintenanceError):
            self.pause("maintenance", max(300, getattr(error, "retry_after", 0)))
        elif error is None:
            self._failures.pop(index, None)
        elif not isinstance(error, (Paused, asyncio.CancelledError)):
            self._record_failure(index)

    def _record_failure(self, index):
        if not self.paused:
            now = time.monotonic()
            self._failures[index] = now
            if sum(t >= now - 60 for t in self._failures.values()) >= 3:
                self.pause("mass_errors", 300)

    def retry_after(self):
        if not self.paused:
            return "5"
        return str(max(300 if self.reason in DENIALS else 1,
                       math.ceil((self.retry_at or 0) - time.time())))

    def _trim(self, now):
        while self._starts and self._starts[0] <= now - 60:
            self._starts.popleft()

    def configure(self, limits: Limits):
        # Do not recreate the dispatcher or clear active work, pauses or counters.
        self.limits = limits
        self._changed.set()

    async def enter(self, index, *, previous=-math.inf):
        """Admit a single HTTP start, including warm-ups and redirects.

        Earlier deadlines win. A queued bulk request outranks a newly arriving
        public request after four seconds, even with continuous public traffic.
        """
        self._seq += 1
        key = self._seq
        kind = source.get()
        rank = time.monotonic() + 2 * PRIORITIES[kind]
        self._waiting[key] = (rank, previous)
        self._pending[kind] += 1
        self._changed.set()
        try:
            while True:
                if not self.permits(index):
                    raise Paused()
                now = time.monotonic()
                # Re-evaluate against actual timestamps on every wakeup, including
                # a settings change during a redirect or a wait for a free slot.
                limits = self.limits
                delay = previous + limits.proxy_interval_seconds - now
                if delay <= 0:
                    delay = None
                    # A cooling proxy must not hold up eligible work on other slots.
                    first = min((score, k) for k, (score, last) in self._waiting.items()
                                if last + limits.proxy_interval_seconds <= now)
                    if len(self._active) < limits.max_concurrent and first[1] == key:
                        delay = self._last_start + limits.global_interval_seconds - now
                if delay is not None and delay <= 0:
                    self._last_start = now
                    self._active.add(index)
                    self._trim(now)
                    self._starts.append(now)
                    return
                self._changed.clear()
                try:
                    async with asyncio.timeout(delay):
                        await self._changed.wait()
                except TimeoutError:
                    pass
        finally:
            del self._waiting[key]
            self._pending[kind] -= 1
            self._changed.set()

    def leave(self, index):
        self._active.discard(index)
        self._changed.set()

    def snapshot(self, cache):
        self._trim(time.monotonic())
        return dict(queued={k: self._pending[k] for k in PRIORITIES}, active=len(self._active),
                    http_last_minute=len(self._starts), cache_hits=cache.hits, joined=cache.joined,
                    paused=self.paused, reason=self.display_reason, paused_at=self.paused_at,
                    manual_check_allowed=self.manual_check_allowed,
                    retry_at=self.retry_at if self.retry_at and self.retry_at > time.time() else None,
                    interval=self.limits.global_interval_seconds)
