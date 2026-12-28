"""Private state of the single MOBIS process. All updates run on its event loop."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import sqlite3
import time
from dataclasses import asdict, replace
from pathlib import Path
from urllib.parse import urlsplit, unquote, quote

from . import events
from .client import MobisClientError, ProxyPool
from .parser import (
    MobisSourceError,
    MobisBlockedError,
    MobisInvalidResponseError,
    MobisRateLimitedError,
    MobisSessionExpiredError,
    MobisMaintenanceError,
    parse_price,
)
from .config import SUPPORTED_PROXY_SCHEMES
from .dispatcher import Limits, Paused, manual_slot, source

RECHECK = 1800
CAPACITY = 20
FAILURE_LIMIT = 3
# A blocked address must return a real price, even for unattended recovery.
PRICE_REFERENCE = "58310G7A30"
log = logging.getLogger(__name__)


class Conflict(Exception):
    pass


def address(url):
    u = urlsplit(url)
    host = u.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    return f"{u.scheme}://{host}:{u.port}"


def endpoint_key(url):
    """Same identity as the pool's duplicate check, without credentials."""
    parsed = urlsplit(url)
    return parsed.hostname, parsed.port


def build_url(data, old, hosts):
    endpoint = data["endpoint"].strip()
    if "://" not in endpoint:
        endpoint = "http://" + endpoint
    u = urlsplit(endpoint)
    if (
        u.scheme not in SUPPORTED_PROXY_SCHEMES
        or u.path not in ("", "/")
        or u.username is not None
        or not u.port
        or not u.hostname
        or u.query
        or u.fragment
    ):
        raise ValueError()
    host = u.hostname
    if host not in hosts and not ipaddress.ip_address(host).is_global:
        raise ValueError()
    if not re.fullmatch(r"[a-z0-9.:-]+", host):
        raise ValueError()
    password = data.get("password")
    user = data["username"].strip()
    if password is None:
        if old and user and host != urlsplit(old).hostname and urlsplit(old).password:
            raise Conflict("Для смены хоста введите пароль повторно.")
        password = unquote(urlsplit(old).password or "") if old and user else ""
    if not user and password:
        raise ValueError()
    if any(ord(c) < 32 for c in user + password):
        raise ValueError()
    base = address(endpoint)
    if not user:
        return base
    return base.replace(
        "://", "://" + quote(user, safe="") + ":" + quote(password, safe="") + "@", 1
    )


def outcome(exc):
    if exc is None:
        return "ok"
    for cls, label in (
        (asyncio.CancelledError, "interrupted"),
        (Paused, "interrupted"),
        (MobisBlockedError, "blocked"),
        (MobisRateLimitedError, "rate"),
        (MobisSessionExpiredError, "session"),
        (MobisMaintenanceError, "maintenance"),
        (MobisSourceError, "response"),
        (TimeoutError, "timeout"),
    ):
        if isinstance(exc, cls):
            return label
    return "timeout" if "Timeout" in str(exc) else "connection"


def initial(i, url, rev=1):
    return dict(
        id=i + 1,
        url=url,
        name=f"Прокси {i + 1:02d}",
        revision=rev,
        reason="",
        blocked=False,
        since=None,
        retry_at=None,
        failures=0,
        times=[],
        starts=[],
        total=0,
        ok=0,
        failed=0,
        interrupted=0,
        last=None,
        last_at=None,
        health=None,
        checked_at=None,
        check_ms=None,
    )


class Registry(ProxyPool):
    def __init__(self, client, path):
        super().__init__(client.settings, client.dispatcher)
        if (
            len(self.states) != CAPACITY
            or len(
                {
                    (urlsplit(s.proxy).hostname, urlsplit(s.proxy).port)
                    for s in self.states
                }
            )
            != CAPACITY
        ):
            raise ValueError("MOBIS requires 20 different proxies")
        self.hosts = {urlsplit(s.proxy).hostname for s in self.states}
        self.client = client
        self.db = sqlite3.connect(path)
        Path(path).chmod(0o600)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=NORMAL;
        CREATE TABLE IF NOT EXISTS pool(id INTEGER PRIMARY KEY, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS request_limits(
            id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL,
            max_concurrent INTEGER NOT NULL, global_interval_seconds REAL NOT NULL,
            proxy_interval_seconds REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS denials(
            host TEXT NOT NULL, port INTEGER NOT NULL, denied_at REAL NOT NULL,
            PRIMARY KEY(host, port));
        CREATE TABLE IF NOT EXISTS alerts(id INTEGER PRIMARY KEY, proxy INTEGER, endpoint TEXT,
            reason TEXT, created REAL, next REAL DEFAULT 0, attempts INTEGER DEFAULT 0, sent REAL);
        """)
        saved_limits = self.db.execute(
            "SELECT revision,max_concurrent,global_interval_seconds,proxy_interval_seconds "
            "FROM request_limits WHERE id=1"
        ).fetchone()
        if saved_limits:
            self.dispatcher.configure(Limits.parse(dict(saved_limits)))
        self.rows = []
        with self.db:
            for s in self.states:
                saved = self.db.execute(
                    "SELECT data FROM pool WHERE id=?", (s.index,)
                ).fetchone()
                r = json.loads(saved[0]) if saved else initial(s.index, s.proxy)
                self.rows.append(r)
                s.proxy = r["url"]
                s.disabled = r["reason"]
                if r.get("revision") is None:
                    raise ValueError("Invalid registry")
                # Apply the last known denials before the first assignment.
                # A normal lookup, expiry or restart is never proof of recovery.
                if s.proxy and (r.get("blocked") or r["last"] == "blocked" or r["health"] == "blocked"):
                    denied_at = r["last_at"] if r["last"] == "blocked" else r["checked_at"]
                    self._block(s, r.get("blocked_at") or denied_at or time.time())
                    self.save(s)
                # Apply the new limit to active rows saved under the old policy.
                if not s.disabled and r["failures"] >= FAILURE_LIMIT:
                    self.disable(s, "three_failures")
                    self.save(s)
                elif not saved:
                    self.save(s)
        self.client.dispatcher.attach(self.db, self.rows)
        self.reindex()

    async def set_limits(self, values):
        requested = Limits.parse(values)
        async with self.condition:
            if requested.revision != self.dispatcher.limits.revision:
                raise Conflict("Настройки запросов уже изменены. Обновите данные.")
            limits = replace(requested, revision=requested.revision + 1)
            # Publish only after commit. No await between checking the revision,
            # committing and waking all HTTP, page and proxy waiters.
            with self.db:
                self.db.execute(
                    "INSERT OR REPLACE INTO request_limits "
                    "(id,revision,max_concurrent,global_interval_seconds,proxy_interval_seconds) "
                    "VALUES (1,:revision,:max_concurrent,:global_interval_seconds,:proxy_interval_seconds)",
                    asdict(limits),
                )
            self.dispatcher.configure(limits)
            self.condition.notify_all()
            return asdict(limits)

    def reindex(self):
        self.client._states_by_proxy = {s.proxy: s for s in self.states if s.proxy}

    def save(self, s):
        self.db.execute(
            "INSERT OR REPLACE INTO pool VALUES(?,?)",
            (s.index, json.dumps(self.rows[s.index])),
        )

    def shutdown(self):
        self.db.close()

    def _block(self, s, when, *, notify=False):
        # Also remember the endpoint across removal, re-addition and edits.
        r = self.rows[s.index]
        self.db.execute(
            "INSERT OR REPLACE INTO denials VALUES(?,?,?)",
            (*endpoint_key(s.proxy), when),
        )
        if not r.get("blocked"):
            r["revision"] += 1
        r.update(blocked=True, blocked_at=when)
        if not s.disabled:
            s.disabled = r["reason"] = "blocked"
            r["since"] = when
            if notify:
                self.db.execute(
                    "INSERT INTO alerts(proxy,endpoint,reason,created) VALUES(?,?,?,?)",
                    (r["id"], address(r["url"]), "blocked", when),
                )
        if s.disabled != "manual":
            r["retry_at"] = max(r["retry_at"] or 0, when + RECHECK)
        remaining = min(30, when + 30 - time.time())
        if remaining > 0:
            s.denied_until = max(s.denied_until, time.monotonic() + remaining)

    def _clear_block(self, s):
        r = self.rows[s.index]
        self.db.execute("DELETE FROM denials WHERE host=? AND port=?", endpoint_key(s.proxy))
        r.update(blocked=False, blocked_at=None)
        if s.disabled == "manual":
            r["revision"] += 1
        else:
            self.enable(s)

    def _finish_check(self, s, manual, elapsed, error):
        r = self.rows[s.index]
        passed = error is None and (s.disabled != "slow" or elapsed < 4)
        if r.get("blocked"):
            if passed and r.get("check_detail") == "price":
                self._clear_block(s)
                return
        elif manual:
            # A manual probe must not override unrelated automatic holds.
            return
        elif passed and r["retry_at"]:
            self.enable(s)
            return
        if r["retry_at"]:
            r["retry_at"] = time.time() + RECHECK

    def disable(self, s, reason):
        r = self.rows[s.index]
        was_active = not s.disabled
        s.disabled = r["reason"] = reason
        now = time.time()
        r.update(
            since=now,
            revision=r["revision"] + 1,
            retry_at=now + RECHECK if reason in ("three_failures", "five_failures", "slow") else None,
        )
        if was_active:
            self.db.execute(
                "INSERT INTO alerts(proxy,endpoint,reason,created) VALUES(?,?,?,?)",
                (r["id"], address(r["url"]), reason, now),
            )

    def enable(self, s):
        r = self.rows[s.index]
        if r.get("blocked"):
            raise Conflict("Сначала проверьте доступ прокси к MOBIS и дождитесь подтверждения цены.")
        s.disabled = ""
        s.failures = 0
        r.update(
            reason="",
            since=None,
            revision=r["revision"] + 1,
            retry_at=None,
            failures=0,
            window=[],
        )

    def snapshot(self):
        now = time.time()
        result = []
        for s, r in zip(self.states, self.rows):
            if not s.proxy:
                continue
            u = urlsplit(s.proxy)
            t = r["times"]
            result.append(
                {
                    k: v
                    for k, v in r.items()
                    if k not in ("url", "times", "window", "starts")
                }
                | dict(
                    endpoint=address(s.proxy),
                    username=unquote(u.username or ""),
                    has_password=bool(u.password),
                    busy=s.busy,
                    per_minute=sum(x > now - 60 for x in r["starts"]),
                    average_ms=round(sum(t) / len(t)) if t else None,
                    samples=len(t),
                )
            )
        pending = self.db.execute(
            "SELECT COUNT(*) FROM alerts WHERE sent IS NULL"
        ).fetchone()[0]
        return dict(proxies=result, capacity=CAPACITY, pending=pending,
                    limits=asdict(self.dispatcher.limits),
                    dispatcher=self.dispatcher.snapshot(self.client.cache))

    def start(self, s):
        r = self.rows[s.index]
        now = time.time()
        r["starts"] = [x for x in r["starts"] if x > now - 60] + [now]

    async def acquire(self, route):
        s = await super().acquire(route)
        self.start(s)
        return s

    async def release(self, s, elapsed, error, *, diagnostic=False, check_revision=None):
        # Record before releasing the slot. There is only one operation per slot.
        r = self.rows[s.index]
        code = outcome(error)
        ms = round(elapsed * 1000)
        r.update(last=code, last_at=time.time(), total=r["total"] + 1)
        if code == "interrupted":
            r["interrupted"] += 1
        else:
            r["ok" if code == "ok" else "failed"] += 1
            r["times"] = (r["times"] + [ms])[-20:]
        try:
            with self.db:
                if code == "blocked":
                    self._block(s, r["last_at"], notify=self.client.dispatcher.individual_denial(error))
                elif check_revision is not None:
                    if r["revision"] == check_revision:
                        self._finish_check(s, diagnostic, elapsed, error)
                elif not diagnostic and not s.disabled and code not in ("interrupted", "rate", "maintenance"):
                    r["failures"] = 0 if code == "ok" else r["failures"] + 1
                    r["window"] = (r.get("window", []) + [ms])[-5:]
                    if r["failures"] >= FAILURE_LIMIT:
                        self.disable(s, "three_failures")
                    elif sum(v >= 6000 for v in r["window"]) >= 3:
                        self.disable(s, "slow")
                self.save(s)
        finally:
            async with self.condition:
                self._finish(s, error)

    def slot(self, i, revision):
        if (
            not 1 <= i <= CAPACITY
            or not self.states[i - 1].proxy
            or self.rows[i - 1]["revision"] != revision
        ):
            raise Conflict("Запись изменилась. Обновите список.")
        return self.states[i - 1]

    async def change(self, op, i, data):
        async with self.condition:
            if op == "add":
                s = next((x for x in self.states if not x.proxy), None)
                if s is None:
                    raise Conflict(
                        "Уже настроено 20 прокси. Измените существующую запись."
                    )
            else:
                s = self.slot(i, data["revision"])
            r = self.rows[s.index]
            if s.busy and op != "disable":
                raise Conflict("Прокси занят. Повторите после завершения запроса.")
            old_client = None
            with self.db:
                if op == "enable":
                    if s.disabled:
                        self.enable(s)
                elif op == "disable":
                    if s.disabled != "manual":
                        self.disable(s, "manual")
                elif op == "reset-counters":
                    # Preserve the last diagnosis, rotation state and all cooldowns.
                    r.update(
                        total=0, ok=0, failed=0, interrupted=0, failures=0,
                        times=[], starts=[], window=[], revision=r["revision"] + 1,
                    )
                    s.failures = 0
                elif op == "delete":
                    self.disable(s, "deleted")
                    self.rows[s.index] = initial(s.index, None, r["revision"])
                    self.rows[s.index]["reason"] = "deleted"
                    old_client = s.client
                    s.generation += 1
                    s.proxy = s.client = None
                    s.warmed.clear()
                elif op in ("add", "edit"):
                    url = build_url(data, s.proxy, self.hosts)
                    key = endpoint_key(url)
                    if any(
                        x != s
                        and x.proxy
                        and endpoint_key(x.proxy) == key
                        for x in self.states
                    ):
                        raise Conflict("Этот адрес и порт уже используются.")
                    if s.proxy != url:
                        old_client = s.client
                        s.client = None
                        s.warmed.clear()
                        s.generation += 1
                        s.proxy = url
                        was_manual = s.disabled == "manual"
                        blocked_at = r.get("blocked_at")
                        saved = self.db.execute(
                            "SELECT denied_at FROM denials WHERE host=? AND port=?", key
                        ).fetchone()
                        r = self.rows[s.index] = initial(s.index, url, r["revision"])
                        s.disabled = r["reason"] = "manual" if was_manual else ""
                        if was_manual:
                            r["since"] = time.time()
                        if saved or blocked_at:
                            self._block(s, saved[0] if saved else blocked_at)
                    r.update(
                        name=data["name"].strip() or f"Прокси {s.index + 1:02d}",
                        revision=r["revision"] + 1,
                    )
                else:
                    raise ValueError()
                self.reindex()
                self.save(s)
            self.condition.notify_all()
        if old_client:
            await old_client.aclose()

    async def check(self, i, revision, *, manual=False):
        # Reserve just this slot. The dispatcher still limits all outbound HTTP.
        async with self.condition:
            gate = self.client.dispatcher
            if gate.paused and not (manual and gate.manual_check_allowed):
                raise Conflict("Запросы к MOBIS приостановлены.")
            s = self.slot(i, revision)
            if s.busy:
                raise Conflict("Прокси занят.")
            if s.denied_until > time.monotonic():
                raise Conflict("Для этого прокси ещё действует пауза после отказа MOBIS.")
            s.busy = True
            r = self.rows[s.index]
            self.start(s)
        token = source.set("service")
        slot_token = manual_slot.set(s.index if manual else None)
        s.queue_seconds = 0.0
        start = time.monotonic()
        error = None
        require_price = manual or r.get("blocked")
        number = PRICE_REFERENCE if require_price else "877112K000"
        detail = None
        try:
            # A known query validates the actual catalogue response, not just TCP.
            params = dict(pageIndex=1, hkgb="H", vtyp="", catSeq="", srchType="ptno", inText=number)
            with events.lookup("manual" if manual else "auto", "check"), events.page(
                self.client.history, params
            ) as event:
                event.attempt = 1
                async with asyncio.timeout(25):
                    html = await self.client._get_once(
                        "/simple_search_partLoad_v2.do", params, "/simple_search_part.do", s.proxy
                    )
                    part = event.done(parse_price(html, number))
                    priced = part and part.price and int(part.price) > 0
                    detail = "no_match" if part is None else "price" if priced else "no_price"
                    if require_price and not priced:
                        raise MobisInvalidResponseError("Control part price not confirmed")
        except asyncio.CancelledError as exc:
            error = exc
            raise
        except (MobisSourceError, MobisClientError, TimeoutError) as exc:
            if isinstance(exc, TimeoutError) and s.waiting_for_http:
                # A local queue deadline says nothing about the remote proxy.
                error = Paused("Local queue timeout")
            else:
                error = exc
                self.dispatcher.observe(s.index, exc, check=True)
                await self.client._discard_client(s)
        except Exception as exc:
            # A failed parser or transport must never look like a successful check.
            error = exc
            raise
        finally:
            manual_slot.reset(slot_token)
            source.reset(token)
            if error is None:
                self.client.dispatcher.observe(s.index, None)
            elapsed = max(0, time.monotonic() - start - s.queue_seconds)
            r.update(
                health=outcome(error),
                check_detail=detail,
                checked_at=time.time(),
                check_ms=round(elapsed * 1000),
            )
            await self.release(s, elapsed, error, diagnostic=manual, check_revision=revision)
        return r["health"]

    async def recover(self):
        while True:
            await asyncio.sleep(15)
            if self.client.dispatcher.paused:
                continue
            # At most one overdue check per tick, including after a long pause.
            due = [r for r in self.rows if r["retry_at"] and r["retry_at"] <= time.time()
                   and not self.states[r["id"] - 1].busy]
            if due:
                r = min(due, key=lambda row: row["retry_at"])
                try:
                    await self.check(r["id"], r["revision"])
                except Conflict:
                    pass
                except Exception as exc:
                    log.error("Proxy recovery failed: %s", type(exc).__name__)

    def lease(self):
        now = time.time()
        with self.db:
            row = self.db.execute(
                "SELECT * FROM alerts WHERE sent IS NULL AND next<=? ORDER BY id LIMIT 1",
                (now,),
            ).fetchone()
            if row:
                self.db.execute(
                    "UPDATE alerts SET next=?,attempts=attempts+1 WHERE id=?",
                    (now + min(3600, 120 * 2 ** min(5, row["attempts"])), row["id"]),
                )
                return dict(row)

    def acknowledge(self, i):
        with self.db:
            self.db.execute("UPDATE alerts SET sent=? WHERE id=?", (time.time(), i))
