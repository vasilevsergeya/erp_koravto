"""Private request history tests use synthetic metadata, no supplier traffic."""

import asyncio
import sqlite3
import time
from threading import Event

import pytest
from mobis_api import history


def record(**data):
    now = time.time()
    event = {
        "request_id": "0123456789abcdef",
        "started_at": now - 0.6,
        "finished_at": now,
        "duration_ms": 600,
        "source": "ai",
        "part_number": "AB123456",
        "brand": "HYUNDAI",
        "operation": "availability",
        "page": 1,
        "attempt": 1,
        "proxy_id": 2,
        "phase": "request",
        "http_status": 200,
        "result": "ok",
        "reason": None,
    }
    return {**event, **data}


def test_persistent_fifo_filters_and_safe_paging(tmp_path):
    async def run():
        path = tmp_path / "events.db"
        db = history.History(path)
        await db.start()
        first = record(part_number="ab-123 456")
        denied = record(
            source="public",
            operation="stores",
            part_number="XX999",
            proxy_id=8,
            result="blocked",
            reason="black_y",
            page=13,
            attempt=3,
        )
        db.record(**first)
        db.record(**denied)
        db.record(**record(phase="redirect", result="redirect", http_status=301))
        db.record(**record(phase="cache", result="empty", http_status=None, proxy_id=None))
        one = await db.query(limit=2)
        assert [x["id"] for x in one["items"]] == [4, 3]
        assert one["next_before"] == 3
        assert one["dropped"] == 0
        db.record(**record(phase="joined", http_status=None, proxy_id=None))
        two = await db.query(before=one["next_before"], limit=2)
        assert two["next_before"] is None
        assert two["items"] == [dict(denied, id=2), dict(first, part_number="AB123456", id=1)]
        assert [x["id"] for x in (await db.query(phase="http"))["items"]] == [3, 2, 1]
        await db.close()
        assert path.stat().st_mode & 0o777 == 0o600
        db = history.History(path)
        await db.start()
        assert (await db.query(result="error"))["items"] == [dict(denied, id=2)]
        filters = {
            "source": "public",
            "part_number": "x—9 9",
            "proxy_id": 8,
            "operation": "stores",
            "result": "blocked",
            "phase": "request",
            "request_id": denied["request_id"],
            "since": denied["started_at"],
            "until": denied["started_at"],
        }
        assert (await db.query(**filters))["items"] == [dict(denied, id=2)]
        assert (await db.query(source="' OR 1=1 --"))["items"] == []
        assert (await db.query(until=first["started_at"] - 1))["items"] == []
        assert (await db.query(request_id="f" * 16))["items"] == []
        for args in [{"limit": 0}, {"limit": 101}, {"part_number": "%"}]:
            with pytest.raises(ValueError):
                await db.query(**args)
        await db.close()

    asyncio.run(run())


def test_no_credentials_or_messages_in_history(tmp_path):
    async def run():
        path = tmp_path / "history.sqlite3"
        db = history.History(path)
        await db.start()
        secret = "socks5h://user:DO-NOT-STORE@invalid"
        db.record(**record(source="manual", url=secret, reason=secret, body=secret))
        db.record(**record(part_number=secret))
        db.record(**record(source=secret))
        page = await db.query()
        assert page["dropped"] == 2
        assert len(page["items"]) == 1
        assert page["items"][0]["reason"] is None
        assert secret not in str(page)
        await db.close()
        assert b"DO-NOT-STORE" not in path.read_bytes()

    asyncio.run(run())


def test_retention_capacity_and_idle_restart(tmp_path, monkeypatch):
    async def run():
        path = tmp_path / "history.sqlite3"
        db = history.History(path)
        await db.start()
        monkeypatch.setattr(history, "MAX_ROWS", 2)
        old = time.time() - history.RETENTION - 30
        db.record(**record(started_at=old))
        for _ in range(3):
            db.record(**record())
        await db.close()
        with sqlite3.connect(path) as check:
            assert check.execute("SELECT id FROM events ORDER BY id").fetchall() == [(3,), (4,)]
            check.execute("UPDATE events SET started_at = ?", (old,))
        check.close()
        db = history.History(path)
        await db.start()
        db.record(**record())
        assert [r["id"] for r in (await db.query())["items"]] == [5]
        await db.close()
        with sqlite3.connect(path) as check:
            assert check.execute("SELECT count(*) FROM events").fetchone()[0] == 1
        check.close()

    asyncio.run(run())


def test_failure_does_not_break_service_and_recovers(tmp_path):
    async def run():
        db = history.History(tmp_path / "missing" / "events.db")
        await db.start()
        db.record(**record())
        with pytest.raises(OSError):
            await db.query()
        (tmp_path / "missing").mkdir()
        db.record(**record())
        page = await db.query()
        assert page["dropped"] == 1
        assert len(page["items"]) == 1
        await db.close()

    asyncio.run(run())


def test_bounded_nonblocking_queue(tmp_path, monkeypatch):
    async def run():
        db = history.History(tmp_path / "events.db")
        await db.start()
        monkeypatch.setattr(history, "MAX_PENDING", 1)
        gate = Event()
        write = db._insert

        def slow_insert(values):
            assert gate.wait(2)
            write(values)

        monkeypatch.setattr(db, "_insert", slow_insert)
        db.record(**record())
        db.record(**record())
        gate.set()
        page = await db.query()
        assert page["dropped"] == 1
        assert len(page["items"]) == 1
        await db.close()

    asyncio.run(run())
