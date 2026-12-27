"""ERP administration of MOBIS. The private control socket is never routed by Caddy."""

import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from app.api.auth import admin_user
from app.core.config import config
from app.core.settings import direct_secret
from app.integrations.gmail_imap import imap_credentials
from app.services.notifications import SessionLocal, smtp_send, smtp_settings

router = APIRouter(
    prefix="/api/admin/proxies", dependencies=[Depends(admin_user)], tags=["proxies"]
)
SOCKET = "/run/mobis-admin/pool.sock"
log = logging.getLogger("crm")
REASONS = {
    "three_failures": "3 ошибки подряд",
    "five_failures": "5 ошибок подряд",
    "slow": "3 ответа от 6 секунд среди последних 5",
    "manual": "выключен администратором",
    "deleted": "удалён администратором",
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
    return await call_pool("list")


@router.post("")
async def add_proxy(data: Edit):
    return await save_proxy(0, data)


@router.put("/{proxy_id}")
async def save_proxy(proxy_id: int, data: Edit):
    payload = data.model_dump(exclude={"password"})
    if data.password is not None:
        payload["password"] = data.password.get_secret_value()
    return await call_pool("edit" if proxy_id else "add", id=proxy_id, **payload)


@router.post("/{proxy_id}/{action}")
async def update_proxy(
    proxy_id: int,
    action: Literal["enable", "disable", "check", "delete"],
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
    reason = REASONS[row["reason"]]
    next_step = (
        "Повторная проверка через 30 минут. После успешной проверки прокси вернётся в ротацию."
        if row["reason"] in ("three_failures", "five_failures", "slow")
        else "Автовозврат отключён."
    )
    when = datetime.fromtimestamp(row["created"], timezone.utc).strftime(
        "%d.%m.%Y %H:%M UTC"
    )
    smtp_send(
        cfg,
        recipient,
        f"MOBIS · прокси №{row['proxy']} исключён из ротации",
        f"{when}\nПрокси №{row['proxy']} ({row['endpoint']})\nПричина — {reason}.\n{next_step}\n\n"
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
