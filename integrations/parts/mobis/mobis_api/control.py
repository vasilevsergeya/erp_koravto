"""Private Unix sockets. Neither channel is mounted in the public web proxy."""

import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from . import events
from .history import History
from .client import MobisUnavailableError, lookup_budget
from .inventory import parse_inventory, normalize_part_number, UpstreamError
from .parser import MobisInvalidResponseError, validate_source_status
from .registry import Conflict, Registry, outcome
from .dispatcher import source

log = logging.getLogger(__name__)


def stamp():
    return datetime.now(timezone.utc).isoformat()


def parse_first(html):
    validate_source_status(html)
    try:
        return parse_inventory(html).to_dict()
    except UpstreamError as e:
        raise MobisInvalidResponseError(e.code) from None


async def stock(client, number):
    number = normalize_part_number(number)

    async def lookup(code):
        started = time.monotonic()
        tried = []
        try:
            result = await client._collect_with_retry(
                "/simple_search_inventoryLoad_v2.do",
                dict(
                    pageIndex=1, hkgb=code, stype="", sido="", sigungu="", ptno=number
                ),
                "/simple_search_inventory.do",
                parse_first,
                tried,
            )
            result.update(status="ok", error=None)
        except MobisUnavailableError as e:
            result = dict(
                status="error",
                error=outcome(e.__cause__ or e),
                value=None,
                pages=None,
                rows_on_first_page=None,
                lower_bound=None,
                exact=None,
            )
        result.update(
            duration_ms=round((time.monotonic() - started) * 1000),
            attempts=len(tried),
            proxies_tried=[t[0] for t in tried],
            checked_at=stamp(),
            proxy_id=tried[-1][0] if tried else None,
            proxy_endpoint=tried[-1][1] if tried else None,
        )
        return result

    with events.lookup("stock", "stock"):
        async with lookup_budget():
            kia, hyundai = await asyncio.gather(lookup("K"), lookup("H"))
    count = sum(x["status"] == "ok" for x in (kia, hyundai))
    return dict(
        part_number=number,
        kia=kia["value"],
        hyundai=hyundai["value"],
        details=dict(kia=kia, hyundai=hyundai),
        status=("unavailable", "partial", "ok")[count],
        checked_at=stamp(),
    )


def stock_snapshot(pool):
    rows = []
    for r in pool.snapshot()["proxies"]:
        u = urlsplit(r["endpoint"])
        rows.append(
            dict(
                id="proxy_" + str(r["id"]),
                host=u.hostname,
                port=u.port,
                protocol=u.scheme.replace("socks5h", "socks5"),
                assigned_ip=None,
                active=not r["reason"],
                endpoint=u.netloc,
                enabled=not r["reason"],
                busy=r["busy"],
                available=not r["reason"] and not r["busy"],
                disabled_reason=r["reason"] or None,
                retry_after_seconds=max(0, int((r["retry_at"] or 0) - time.time())),
                successes=r["ok"],
                failures=r["failed"],
                consecutive_failures=r["failures"],
                average_response_ms=r["average_ms"],
                last_checked=r["last_at"],
                last_error=r["last"] if r["last"] != "ok" else None,
            )
        )
    return dict(
        proxies=rows,
        active=sum(r["enabled"] for r in rows),
        total=len(rows),
        busy=sum(r["busy"] for r in rows),
        rotation="round_robin",
        direct_fallback=False,
        min_interval_seconds=pool.dispatcher.limits.proxy_interval_seconds,
        max_attempts=5,
    )


async def dispatch(pool, data, stock_only):
    op = data["op"]
    if stock_only:
        if op == "stock":
            token = source.set("service")
            try:
                return await stock(pool.client, data["part_number"])
            finally:
                source.reset(token)
        if op == "status":
            return stock_snapshot(pool)
        raise ValueError()
    if op == "limits":
        return await pool.set_limits({k: v for k, v in data.items() if k != "op"})
    if op == "history":
        return await pool.client.history.query(**{k: v for k, v in data.items() if k != "op"})
    if op == "lease":
        return pool.lease()
    if op == "ack":
        return pool.acknowledge(data["id"])
    if op == "resume":
        if not pool.client.dispatcher.resume(data):
            raise Conflict("Пауза изменилась или возобновление пока недоступно.")
    elif op == "check":
        await pool.check(data["id"], data["revision"], manual=True)
    elif op != "list":
        await pool.change(op, data.get("id"), data)
    return pool.snapshot()


@asynccontextmanager
async def control(client, directory):
    if not directory:
        yield
        return
    root = Path(directory)
    pool = client.pool = Registry(client, root / "registry.sqlite3")
    history = client.history = client.cache.history = History(root / "history.sqlite3")
    await history.start()

    async def serve(reader, writer, stock_only):
        data = None
        try:
            async with asyncio.timeout(65):
                data = json.loads(await reader.readline())
                result = await dispatch(pool, data, stock_only)
                reply = dict(status=200, data=result)
        except Conflict as exc:
            reply = dict(status=409, detail=str(exc))
        except (ValueError, TypeError, KeyError):
            reply = dict(
                status=422,
                detail=("Проверьте количество потоков и интервалы."
                        if isinstance(data, dict) and data.get("op") == "limits"
                        else "Проверьте адрес, порт и данные авторизации."),
            )
        except Exception as exc:
            log.error("Proxy service failure: %s", type(exc).__name__)
            reply = dict(status=503, detail="Сервис прокси временно недоступен.")
        try:
            writer.write(json.dumps(reply, ensure_ascii=False).encode() + b"\n")
            await writer.drain()
        except ConnectionError:
            pass
        finally:
            writer.close()

    servers = []
    recovery = asyncio.create_task(pool.recover())
    try:
        for folder, private in (("admin", False), ("stock", True)):
            path = root / folder / "pool.sock"
            if path.exists():
                path.unlink()

            async def accept(r, w, only=private):
                await serve(r, w, only)

            servers.append(
                await asyncio.start_unix_server(accept, path=str(path), limit=8192)
            )
            path.chmod(0o660 if not private else 0o666)
        yield
    finally:
        for srv in servers:
            srv.close()
            await srv.wait_closed()
        recovery.cancel()
        await asyncio.gather(recovery, return_exceptions=True)
        client.history = client.cache.history = None
        await history.close()
        pool.shutdown()
