"""ERP administration of MOBIS. The private control socket is never routed by Caddy."""

import asyncio
import json
import logging
import os
import re
from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from app.api.auth import admin_user
from app.core.config import config
from app.core.settings import direct_secret
from app.integrations.gmail_imap import imap_credentials
from app.services import assistant_mobis
from app.services.notifications import SessionLocal, smtp_send, smtp_settings

router = APIRouter(
    prefix="/api/admin/proxies", dependencies=[Depends(admin_user)], tags=["proxies"]
)
SOCKET = "/run/mobis-admin/pool.sock"
log = logging.getLogger("crm")
REASONS = {
    "blocked": "MOBIS заблокировал доступ с этого адреса",
    "three_failures": "3 ошибки подряд",
    "five_failures": "5 ошибок подряд",
    "slow": "3 ответа от 6 секунд среди последних 5",
    "manual": "выключен администратором",
    "deleted": "удалён администратором",
}
SOURCE_REASONS = {
    "source_blocked": "MOBIS ограничил доступ",
    "source_rate": "Достигнут лимит запросов MOBIS",
    "source_mass_errors": "Ошибки на нескольких прокси",
    "source_maintenance": "MOBIS временно недоступен",
}


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=100)
    endpoint: str = Field(min_length=1, max_length=300)
    username: str = Field(default="", max_length=255)
    password: SecretStr | None = Field(default=None, max_length=255)
    revision: int = Field(default=0, ge=0)


class Revision(BaseModel):
    revision: int = Field(ge=1, strict=True)


class Resume(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    paused_at: float = Field(gt=0)
    confirmed: bool


class RequestLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    revision: int = Field(ge=1, le=2**63 - 1)
    max_concurrent: int = Field(ge=1, le=20)
    global_interval_seconds: float = Field(ge=0.25, le=10, multiple_of=0.01)
    proxy_interval_seconds: float = Field(ge=1, le=10, multiple_of=0.01)

    @field_validator("global_interval_seconds", "proxy_interval_seconds")
    @classmethod
    def check_precision(cls, seconds: float) -> float:
        # Float multiple_of permits a small tolerance. Do not silently round user input.
        if round(seconds, 2) != seconds:
            raise ValueError("Укажите паузу с точностью до сотых секунды.")
        return seconds


class DraftProgress(BaseModel):
    # Keep the draft's text, customer details and article list out of this response.
    draft_id: str
    conversation_id: str
    number: str | None
    total: int
    completed: int
    pending: int
    state: Literal["running", "waiting", "paused"]
    updated_at: float
    resume_at: float | None


HistorySource = Literal["public", "relay", "ai", "bulk", "stock", "manual", "auto", "service"]
HistoryOperation = Literal["price", "stores", "availability", "stock", "check"]
HistoryPhase = Literal["request", "warmup", "redirect", "cache", "joined", "skipped"]
HistoryResult = Literal[
    "ok", "empty", "blocked", "rate", "maintenance", "session", "response", "connection",
    "timeout", "interrupted", "paused", "unavailable", "auth", "redirect",
]
RequestID = Annotated[str, Field(pattern=r"^[a-f0-9]{16}$")]


class HistoryFilters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    before: int | None = Field(default=None, gt=0, le=2**63 - 1)
    limit: int = Field(default=50, ge=1, le=100)
    source: HistorySource | None = None
    part_number: str | None = Field(default=None, max_length=128)
    proxy_id: int | None = Field(default=None, ge=1, le=20)
    operation: HistoryOperation | None = None
    result: HistoryResult | Literal["error"] | None = None
    phase: HistoryPhase | Literal["http"] | None = None
    since: float | None = Field(default=None, ge=0)
    until: float | None = Field(default=None, ge=0)
    request_id: RequestID | None = None

    @field_validator("part_number")
    @classmethod
    def normalize_number(cls, value: str | None) -> str | None:
        if value is None:
            return None
        number = re.sub(r"[\s\-‐‑‒–—−]+", "", value).upper()
        if not re.fullmatch(r"[A-Z0-9]+", number):
            raise ValueError("Некорректный артикул")
        return number


class HistoryItem(BaseModel):
    # Allowlisted response only. Never expose a raw proxy or internal control payload.
    id: int
    request_id: RequestID
    started_at: float
    finished_at: float
    duration_ms: int
    source: HistorySource
    part_number: str = Field(pattern=r"^[A-Z0-9]{1,128}$")
    brand: Literal["HYUNDAI", "KIA"] | None
    operation: HistoryOperation
    page: int
    attempt: int
    proxy_id: int | None
    phase: HistoryPhase
    http_status: int | None
    result: HistoryResult
    reason: str | None = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")


class HistoryPage(BaseModel):
    items: list[HistoryItem]
    next_before: int | None
    dropped: int


async def call_pool(op, **data):
    try:
        async with asyncio.timeout(45):
            reader, writer = await asyncio.open_unix_connection(SOCKET, limit=262144)
            try:
                writer.write(
                    json.dumps(dict(op=op, **data), ensure_ascii=False).encode() + b"\n"
                )
                await writer.drain()
                reply = json.loads(await reader.readline())
            finally:
                writer.close()
                await writer.wait_closed()
    except (OSError, ValueError, TimeoutError) as exc:
        raise HTTPException(503, "Сервис прокси не отвечает.") from exc
    if reply["status"] != 200:
        raise HTTPException(reply["status"], reply["detail"])
    return reply["data"]


@router.get("")
async def list_proxies():
    snapshot = await call_pool("list")
    try:
        async with asyncio.timeout(3):
            rows = await asyncio.to_thread(assistant_mobis.draft_progress)
        snapshot["drafts"] = [DraftProgress.model_validate(row).model_dump() for row in rows]
    except Exception as exc:
        # A failed progress read must not disable proxy management.
        log.warning("proxy.progress_unavailable", extra={"error_type": type(exc).__name__})
        snapshot["drafts"] = None
    return snapshot


@router.get("/history", response_model=HistoryPage)
async def request_history(response: Response, filters: Annotated[HistoryFilters, Query()]):
    if filters.since is not None and filters.until is not None and filters.since > filters.until:
        raise HTTPException(422, "Конец периода раньше начала.")
    response.headers["Cache-Control"] = "private, no-store"
    return await call_pool("history", **filters.model_dump(exclude_none=True))


@router.post("/resume")
async def resume_source(data: Resume):
    if not data.confirmed:
        raise HTTPException(422, "Подтвердите восстановление доступа к MOBIS.")
    # The dispatcher atomically checks the reason and pause timestamp.
    return await call_pool("resume", **data.model_dump())


@router.post("")
async def add_proxy(data: Edit):
    return await save_proxy(0, data)


@router.put("/limits", response_model=RequestLimits)
async def update_limits(data: RequestLimits):
    return await call_pool("limits", **data.model_dump())


@router.put("/{proxy_id}")
async def save_proxy(proxy_id: int, data: Edit):
    payload = data.model_dump(exclude={"password"})
    if data.password is not None:
        payload["password"] = data.password.get_secret_value()
    return await call_pool("edit" if proxy_id else "add", id=proxy_id, **payload)


@router.post("/{proxy_id}/{action}")
async def update_proxy(
    proxy_id: int,
    action: Literal["enable", "disable", "check", "reset-counters", "delete"],
    data: Revision,
):
    return await call_pool(action, id=proxy_id, revision=data.revision)


def deliver(row, recipient):
    with SessionLocal() as db:
        cfg = smtp_settings(db)
        if not (cfg["host"] and cfg["from_email"]):
            gmail = imap_credentials(direct_secret(db, "gmail.credentials") or "")
            if not gmail:
                raise RuntimeError("Mail integration unavailable")
            cfg = dict(
                host="smtp.gmail.com",
                port=465,
                security="ssl",
                username=gmail.email,
                from_email=gmail.email,
                password=gmail._password,
            )
    code = row["reason"]
    if code in SOURCE_REASONS:
        title = "MOBIS · обращения приостановлены"
        detail = SOURCE_REASONS[code]
        next_step = (
            "После восстановления доступа подтвердите его в разделе «Прокси»."
            if code == "source_blocked"
            else "Время следующей попытки указано в разделе «Прокси»."
        )
    else:
        title = f"MOBIS · прокси №{row['proxy']} исключён из ротации"
        detail = f"Прокси №{row['proxy']} ({row['endpoint']})\nПричина — {REASONS[code]}"
        if code == "blocked":
            next_step = (
                "Прокси исключён из ротации до подтверждения цены контрольного артикула 58310G7A30 "
                "при ручной или автоматической проверке.\n"
                "ERP автоматически проверит прокси через 30 минут, если MOBIS доступен. "
                "При общей паузе ERP отложит автопроверку до возобновления запросов."
            )
        elif code in ("three_failures", "five_failures", "slow"):
            next_step = "Повторная проверка через 30 минут. После успешной проверки прокси вернётся в ротацию."
        else:
            next_step = "Автовозврат отключён."
    when = datetime.fromtimestamp(row["created"], timezone.utc).strftime(
        "%d.%m.%Y %H:%M UTC"
    )
    smtp_send(
        cfg,
        recipient,
        title,
        f"{when}\n{detail}.\n{next_step}\n\n"
        f"{config().public_url}/administration/proxies",
        delivery_id=f"mobis-proxy-{row['id']}-{int(row['created'])}",
    )


async def alert_loop():
    recipient = os.getenv("MOBIS_ALERT_TO", "").strip()
    if not recipient:
        return
    while True:
        try:
            row = await call_pool("lease")
            if row:
                await asyncio.to_thread(deliver, row, recipient)
                for attempt in range(5):
                    try:
                        await call_pool("ack", id=row["id"])
                        break
                    except HTTPException:
                        if attempt == 4:
                            raise
                        await asyncio.sleep(2)
                continue
        except Exception as exc:
            log.error("proxy.alert_failed", extra={"error_type": type(exc).__name__})
        await asyncio.sleep(10)
