"""Private, bounded MOBIS request journal. SQLite I/O never runs on the HTTP loop."""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

log = logging.getLogger(__name__)
MAX_ROWS = 200_000
RETENTION = 30 * 86400
MAX_PENDING = 1024


def _part(value: str) -> str:
    number = re.sub(r"[\s\-‐‑‒–—−]+", "", value).upper()
    if not re.fullmatch(r"[A-Z0-9]{1,128}", number):
        raise ValueError("Invalid part number")
    return number


class _Event(BaseModel):
    # No URLs, proxy credentials, client headers, chat text or exception messages.
    model_config = ConfigDict(strict=True, allow_inf_nan=False, hide_input_in_errors=True)
    request_id: str = Field(pattern=r"^[a-f0-9]{16}$")
    started_at: float = Field(ge=0)
    finished_at: float = Field(ge=0)
    duration_ms: int = Field(ge=0, le=2**63 - 1)
    source: Literal["public", "relay", "ai", "bulk", "stock", "manual", "auto", "service"]
    part_number: str
    brand: Literal["HYUNDAI", "KIA"] | None
    operation: Literal["price", "stores", "availability", "stock", "check"]
    page: int = Field(ge=0, le=2**31 - 1)
    attempt: int = Field(ge=0, le=2**31 - 1)
    proxy_id: int | None = Field(ge=1, le=20)
    phase: Literal["request", "warmup", "redirect", "cache", "joined", "skipped"]
    http_status: int | None = Field(ge=100, le=599)
    result: Literal[
        "ok",
        "empty",
        "blocked",
        "rate",
        "maintenance",
        "session",
        "response",
        "connection",
        "timeout",
        "interrupted",
        "paused",
        "unavailable",
        "auth",
        "redirect",
    ]
    reason: str | None = None

    @field_validator("part_number")
    @classmethod
    def normalize(cls, value):
        return _part(value)

    @field_validator("reason")
    @classmethod
    def safe_code(cls, value):
        return value if value and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", value) else None


COLUMNS = ", ".join(_Event.model_fields)
PLACEHOLDERS = ", ".join("?" for _ in _Event.model_fields)


class History:
    """One private SQLite connection on a serial worker, independent of pool state."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mobis-history")
        self._db: sqlite3.Connection | None = None
        self._pending = 0
        self._closed = False
        self.dropped = 0

    def _connect(self):
        if self._db is None:
            self.path.touch(mode=0o600, exist_ok=True)
            self.path.chmod(0o600)
            db = sqlite3.connect(self.path, timeout=0.25)
            try:
                db.row_factory = sqlite3.Row
                db.executescript("""
                    PRAGMA journal_mode=WAL;
                    PRAGMA synchronous=NORMAL;
                    CREATE TABLE IF NOT EXISTS events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, request_id TEXT NOT NULL,
                        started_at REAL NOT NULL, finished_at REAL NOT NULL, duration_ms INTEGER NOT NULL,
                        source TEXT NOT NULL, part_number TEXT NOT NULL, brand TEXT,
                        operation TEXT NOT NULL, page INTEGER NOT NULL, attempt INTEGER NOT NULL,
                        proxy_id INTEGER, phase TEXT NOT NULL, http_status INTEGER,
                        result TEXT NOT NULL, reason TEXT
                    );
                    CREATE INDEX IF NOT EXISTS events_time ON events(started_at);
                    CREATE INDEX IF NOT EXISTS events_request ON events(request_id);
                    CREATE INDEX IF NOT EXISTS events_proxy ON events(proxy_id);
                    CREATE INDEX IF NOT EXISTS events_result ON events(result);
                    CREATE INDEX IF NOT EXISTS events_source ON events(source);
                """)
                with db:
                    self._prune(db)
            except Exception:
                db.close()
                raise
            self._db = db
        return self._db

    @staticmethod
    def _prune(db):
        # IDs never repeat, including after all rows age out. Avoid COUNT or large OFFSET scans.
        db.execute("DELETE FROM events WHERE started_at < ?", (time.time() - RETENTION,))
        db.execute("DELETE FROM events WHERE id <= (SELECT max(id) FROM events) - ?", (MAX_ROWS,))

    async def start(self):
        try:
            await asyncio.get_running_loop().run_in_executor(self._worker, self._connect)
        except (OSError, sqlite3.Error, RuntimeError) as exc:
            # Retry on the next record/read. A broken journal must not prevent MOBIS startup.
            log.error("History unavailable: %s", type(exc).__name__)

    def _insert(self, values):
        db = self._connect()
        with db:
            db.execute(f"INSERT INTO events ({COLUMNS}) VALUES ({PLACEHOLDERS})", values)
            self._prune(db)

    def _drop(self):
        self.dropped += 1
        if self.dropped == 1 or self.dropped % 100 == 0:
            log.warning("MOBIS history records dropped: %d", self.dropped)

    def _done(self, future):
        self._pending -= 1
        if future.cancelled() or future.exception() is not None:
            self._drop()

    def record(self, **kwargs):
        """Schedule a validated record without awaiting the disk or growing an unbounded queue."""
        if self._closed or self._pending >= MAX_PENDING:
            self._drop()
            return
        try:
            row = _Event.model_validate(kwargs)
            values = tuple(row.model_dump().values())
            future = asyncio.get_running_loop().run_in_executor(self._worker, self._insert, values)
            self._pending += 1
            future.add_done_callback(self._done)
        except (ValueError, TypeError, RuntimeError, OSError):
            self._drop()

    def _select(self, where, params):
        db = self._connect()
        return [
            dict(row)
            for row in db.execute(
                f"SELECT id, {COLUMNS} FROM events WHERE {where} ORDER BY id DESC LIMIT ?", params
            )
        ]

    async def query(
        self,
        *,
        before=None,
        limit=50,
        source=None,
        part_number=None,
        proxy_id=None,
        operation=None,
        result=None,
        phase=None,
        since=None,
        until=None,
        request_id=None,
    ):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Invalid page size")
        clauses = ["started_at >= ?"]
        params = [time.time() - RETENTION]
        if phase == "http":
            clauses.append("phase IN ('request', 'warmup', 'redirect')")
            phase = None
        if result == "error":
            clauses.append("result NOT IN ('ok', 'empty', 'redirect')")
            result = None
        for clause, value in (
            ("id < ?", before),
            ("source = ?", source),
            ("proxy_id = ?", proxy_id),
            ("operation = ?", operation),
            ("result = ?", result),
            ("phase = ?", phase),
            ("started_at >= ?", since),
            ("started_at <= ?", until),
            ("request_id = ?", request_id),
            ("instr(part_number, ?) > 0", _part(part_number) if part_number is not None else None),
        ):
            if value is not None:
                clauses.append(clause)
                params.append(value)
        # FIFO also makes pending writes visible before a subsequent admin read.
        rows = await asyncio.get_running_loop().run_in_executor(
            self._worker, self._select, " AND ".join(clauses), [*params, limit + 1]
        )
        return {
            "items": rows[:limit],
            "next_before": rows[limit - 1]["id"] if len(rows) > limit else None,
            "dropped": self.dropped,
        }

    def _shutdown(self):
        if self._db is not None:
            self._db.close()
            self._db = None

    async def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            await asyncio.get_running_loop().run_in_executor(self._worker, self._shutdown)
        finally:
            self._worker.shutdown(wait=False)
