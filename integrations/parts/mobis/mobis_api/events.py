"""Attribute each wire exchange to the initiating lookup, without retaining its payload."""

from __future__ import annotations

import asyncio
import secrets
import time
from contextlib import contextmanager
from contextvars import ContextVar

from .dispatcher import Paused, source
from .parser import (
    MobisBlockedError,
    MobisMaintenanceError,
    MobisRateLimitedError,
    MobisSessionExpiredError,
    MobisSourceError,
    ParsedPrice,
)

# The lookup ID crosses brand tasks and page boundaries. HTTP clients are reused,
# so a proxy or a client object must never carry the previous caller's metadata.
_lookup: ContextVar[tuple[str, str, str] | None] = ContextVar(
    "lookup_info", default=None
)
_exchange: ContextVar[Exchange | None] = ContextVar("exchange", default=None)


@contextmanager
def lookup(origin: str, operation: str):
    token = _lookup.set((secrets.token_hex(8), origin, operation))
    try:
        yield
    finally:
        _lookup.reset(token)


def _classify(error, status):
    # Return fixed codes only. No raw exceptions, URLs, query strings or HTML.
    if isinstance(error, MobisBlockedError):
        if status == 401:
            return "auth", "http_status"
        return "blocked", "http_status" if status == 403 else "black_y"
    if isinstance(error, MobisRateLimitedError):
        return "rate", "retry_after" if getattr(
            error, "retry_after", 0
        ) else "rate_limit"
    if isinstance(error, MobisMaintenanceError):
        return "maintenance", "maintenance"
    if isinstance(error, MobisSessionExpiredError):
        return "session", "session_expired"
    if isinstance(error, Paused):
        return "paused", "paused"
    if isinstance(error, MobisSourceError):
        return "response", "invalid_response"
    if isinstance(error, asyncio.CancelledError):
        return "interrupted", "cancelled"
    message = str(error)
    if (
        isinstance(error, TimeoutError)
        or "Timeout" in message
        or "deadline exceeded" in message
    ):
        return "timeout", "timeout"
    if message == "Mobis request denied":
        return "blocked", "prior_denial"
    if message == "No available proxies":
        return "unavailable", "no_proxies"
    if message == "Mobis access restricted":
        return "paused", "paused"
    if message == "Assigned proxy unavailable":
        return "unavailable", "proxy_unavailable"
    if message.startswith(("Five failed", "Mobis collection failed")):
        return "unavailable", "attempts_exhausted"
    if status is not None and status >= 300:
        return "response", "http_status"
    if "transport error" in message:
        return "connection", "transport_error"
    return "response", "unexpected_error"


def _outcome(value):
    if value is None:
        return "empty", "no_match"
    if isinstance(value, ParsedPrice) and not value.price:
        return "empty", "no_price"
    if (isinstance(value, tuple) and not value[0]) or (
        isinstance(value, dict) and value.get("value") == 0
    ):
        return "empty", "no_stores"
    return "ok", None


class Exchange:
    """One brand/page, including separate records for retries, redirects and warmup."""

    def __init__(self, history, number, brand, operation, page=1):
        self.history = history
        self.number = number
        self.brand = brand
        self.page = page
        self.request_id, self.origin, self.operation = _lookup.get() or (
            secrets.token_hex(8),
            {"onec": "public"}.get(source.get(), source.get()),
            operation,
        )
        self.attempt = 0
        self.proxy_id = None
        self.phase = "skipped"
        self.status = self.end = None
        self.started_at, self.started = time.time(), time.monotonic()
        self.sent = False
        self.waiting = True
        self.result = ("ok", None)

    def start(self, phase, proxy_id):
        self.started_at, self.started = time.time(), time.monotonic()
        self.end = self.status = None
        self.proxy_id = proxy_id
        self.phase = phase
        self.sent = True
        self.waiting = False

    def write(self, result, reason=None):
        if self.history is None:
            return
        elapsed = max(0, (self.end or time.monotonic()) - self.started)
        self.history.record(
            request_id=self.request_id,
            source=self.origin,
            part_number=self.number,
            operation=self.operation,
            brand=self.brand,
            page=self.page,
            attempt=self.attempt,
            proxy_id=self.proxy_id,
            phase=self.phase,
            http_status=self.status,
            started_at=self.started_at,
            finished_at=self.started_at + elapsed,
            duration_ms=round(elapsed * 1000),
            result=result,
            reason=reason,
        )

    def done(self, value):
        self.result = _outcome(value)
        return value

    def flush(self, error=None):
        if self.sent:
            self.write(*(_classify(error, self.status) if error else self.result))
            self.sent = False
            self.status = self.end = None
            self.started_at, self.started = time.time(), time.monotonic()
            self.phase = "skipped"


@contextmanager
def page(history, params):
    is_price = "inText" in params
    event = Exchange(
        history,
        params["inText" if is_price else "ptno"],
        {"H": "HYUNDAI", "K": "KIA"}.get(params["hkgb"]),
        "price" if is_price else "stores",
        int(params["pageIndex"]),
    )
    token = _exchange.set(event)
    try:
        yield event
    except BaseException as exc:
        if event.sent:
            event.flush(exc)
        elif event.waiting:
            event.write(*_classify(exc, None))
        raise
    else:
        event.flush()
    finally:
        _exchange.reset(token)


def begin_http(index, warmup):
    event = _exchange.get()
    if event:
        event.start("warmup" if warmup else "request", index + 1)


def received(response):
    event = _exchange.get()
    if event:
        event.end = time.monotonic()
        event.status = response.status_code
        if response.has_redirect_location:
            event.phase = "redirect"
            event.result = ("redirect", None)
            event.flush()
            event.result = ("ok", None)
            event.waiting = True


def warmup_complete():
    event = _exchange.get()
    if event:
        event.flush()
        event.waiting = True


def reuse(history, key, phase, result=None, error=None, started=None):
    if history is None:
        return
    kind, number, brand = key
    event = Exchange(history, number, brand, "price" if kind == "price" else "stores")
    event.phase = phase
    if started:
        event.started_at, event.started = started
    if error is not None:
        event.write(*_classify(error, None))
    else:
        event.write(*_outcome(result.price if kind == "price" else (result.stores,)))
