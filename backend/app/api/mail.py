import asyncio
import mimetypes
import re
import sqlite3
from contextlib import asynccontextmanager, closing
from pathlib import Path as FilePath
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, HTTPException, Path, Query
from fastapi.responses import FileResponse, Response
from itsdangerous import BadSignature
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.auth import current_user
from app.core.db import get_db
from app.core.settings import direct_secret
from app.integrations.gmail import THREAD_ID, GmailError, GmailMailbox, bearer, belongs_to, describe
from app.integrations.gmail_imap import imap_credentials
from app.integrations.onec import OneCAdapter, OneCError
from app.services.delivery import customer_delivery
from app.services.mail_matches import match_page, page_signer, remember_email_lookup
from app.services.onec_customers import connection_settings

router = APIRouter(prefix="/api/mail", tags=["mail"], dependencies=[Depends(current_user)])

_ERRORS = {
    "imap_login": (
        502,
        "Gmail отклонил вход. Проверьте полный адрес ящика и пароль приложения Google.",
    ),
    "imap_unavailable": (
        502,
        "Не удалось подключиться к Gmail по IMAP. Проверьте доступ к IMAP и повторите попытку.",
    ),
    "all_mail_hidden": (502, "В настройках ярлыков Gmail включите показ папки «Вся почта» в IMAP."),
    "page_expired": (409, "Список писем изменился. Обновите почту."),
    "invalid_credentials": (
        502,
        "Токен Gmail недействителен или истёк. Обновите его в настройках.",
    ),
    "access_denied": (
        502,
        "Gmail отказал в доступе. Проверьте право gmail.readonly и доступность Gmail API.",
    ),
    "not_found": (404, "Цепочка писем больше недоступна."),
    "rate_limited": (503, "Gmail временно ограничил частоту запросов. Повторите позже."),
    "too_large": (413, "Цепочка слишком велика для просмотра в ERP."),
}


def gmail_setting(db: Session = Depends(get_db)):
    value = direct_secret(db, "gmail.credentials")
    db.commit()
    return value


@asynccontextmanager
async def mailbox(value):
    try:
        async with asyncio.timeout(45):
            imap = imap_credentials(value)
            if imap:
                yield imap
            else:
                async with httpx.AsyncClient(
                    timeout=15, follow_redirects=False, trust_env=False
                ) as client:
                    yield GmailMailbox(client, await bearer(client, value))
    except (GmailError, httpx.HTTPError, TimeoutError, KeyError, TypeError, ValueError) as exc:
        code = str(exc) if isinstance(exc, GmailError) else "unavailable"
        status, message = _ERRORS.get(code, (502, "Не удалось получить ответ от Gmail."))
        raise HTTPException(status, message) from None


@router.get("/dialogs")
async def dialogs(
    page: str = Query("", max_length=1024),
    q: str = Query("", max_length=200, pattern=r"^[^\x00-\x1f\x7f]*$"),
    value: str = Depends(gmail_setting),
):
    if not value:
        return {"mailbox": None, "dialogs": [], "next": None}
    async with mailbox(value) as gmail:
        result = await gmail.dialog_page(page, q)
    if result["dialogs"]:
        emails = sorted({row["email"].strip().lower() for row in result["dialogs"]})
        result["match_ticket"] = page_signer(value).dumps(emails)
    return result


class MatchPage(BaseModel):
    ticket: str = Field(min_length=1, max_length=1_000_000)


@router.post("/dialogs/customer-matches")
def dialog_customer_matches(
    body: MatchPage, value: str = Depends(gmail_setting), db: Session = Depends(get_db)
):
    if not value:
        raise HTTPException(409, "Почта Gmail ещё не подключена.")
    try:
        emails = page_signer(value).loads(body.ticket)
    except BadSignature:
        raise HTTPException(400, "Обновите список почтовых диалогов.") from None
    return match_page(db, emails)


@router.get("/dialogs/messages")
async def dialog_messages(
    email: str = Query(max_length=254, pattern=r"^[^@\s<>\x00-\x1f\x7f]+@[^@\s<>\x00-\x1f\x7f]+$"),
    page: str = Query("", max_length=1024),
    value: str = Depends(gmail_setting),
):
    if not value:
        raise HTTPException(409, "Почта Gmail ещё не подключена.")
    async with mailbox(value) as gmail:
        return await gmail.dialog_page(page, "", email)


@router.get("/threads")
async def threads(
    page: str = Query("", max_length=1024),
    q: str = Query("", max_length=200, pattern=r"^[^\x00-\x1f\x7f]*$"),
    value: str = Depends(gmail_setting),
):
    if not value:
        return {"mailbox": None, "threads": [], "next": None}
    async with mailbox(value) as gmail:
        return await gmail.threads(page, q)


@router.get("/threads/{thread_id}")
async def thread(
    thread_id: str = Path(pattern="^" + THREAD_ID + "$"), value=Depends(gmail_setting)
):
    if not value:
        raise HTTPException(409, "Почта Gmail ещё не подключена.")
    async with mailbox(value) as gmail:
        return await gmail.thread(thread_id)


def onec_settings(db: Session = Depends(get_db)):
    settings = connection_settings(db)
    db.commit()
    return settings


@router.get("/threads/{thread_id}/customer")
async def customer(
    thread_id: str = Path(pattern="^" + THREAD_ID + "$"),
    value: str = Depends(gmail_setting),
    email: str = Query(max_length=254, pattern=r"^[^@\s<>]+@[^@\s<>]+$"),
    settings=Depends(onec_settings),
):
    if not value:
        raise HTTPException(409, "Почта Gmail ещё не подключена.")
    values, fingerprint = settings
    if not all(values):
        return {"status": "not_configured", "clients": []}
    async with mailbox(value) as gmail:
        summary = describe(await gmail.metadata(thread_id), await gmail.address())
        if not summary or not belongs_to(summary, email):
            raise HTTPException(404, "Адрес не найден в этой переписке.")
    try:
        clients = await OneCAdapter(*values).customers_by_email(email)
    except OneCError:
        raise HTTPException(502, "Не удалось получить данные клиента из 1С.") from None
    await remember_email_lookup(fingerprint, email, clients)
    return await asyncio.to_thread(customer_delivery, {"status": "ok", "clients": clients})


@router.get("/status")
def sync_status(db: Session = Depends(get_db)):
    from app.models import MailSync
    from app.services.mail_dialogs import connected_channel
    channel = connected_channel(db)
    record = db.get(MailSync, channel) if channel else None
    return {"configured": bool(direct_secret(db, "gmail.credentials")),
            "mailbox": record.mailbox if record else None,
            "updated_at": record.updated_at if record else None,
            "importing": bool(record and record.checkpoint.get("older"))}


ARCHIVE_ROOT = FilePath("/data/files/gmail-images-v1")


def archived_image(channel, provider_id, index, name, section=None):
    """Look up a private object only after checking access to its message."""
    manifest = ARCHIVE_ROOT / "index.sqlite3"
    if not manifest.is_file():
        return None
    with closing(sqlite3.connect(manifest.as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
        if section is None:
            row = conn.execute(
                "SELECT sha256, bytes FROM image WHERE channel=? AND provider_id=? "
                "AND file_index=? AND name=?", (channel, provider_id, index, name)
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT sha256, bytes FROM image WHERE channel=? AND provider_id=? "
                "AND section=? AND file_index IS NULL", (channel, provider_id, section)
            ).fetchone()
    if row and re.fullmatch(r"[a-f0-9]{64}", row[0]):
        path = ARCHIVE_ROOT / "objects" / row[0][:2] / row[0]
        try:
            if path.stat().st_size == row[1]:
                return path
        except FileNotFoundError:
            pass
    return None


def mail_attachment_info(message_id: str, index: int = Path(ge=0),
                         db: Session = Depends(get_db), user=Depends(current_user),
                         preview: int | None = Query(None, ge=1, le=640)):
    from app.models import Message, MessageHidden
    from app.services.mail_dialogs import connected_channel
    msg = db.get(Message, message_id)
    if not msg or msg.deleted or msg.channel_id != connected_channel(db) or db.get(MessageHidden, (user.id, msg.id)):
        raise HTTPException(404, "Письмо не найдено")
    meta = msg.mail_meta or {}
    names = meta.get("attachments") or []
    if index >= len(names) or not meta.get("provider_id"):
        raise HTTPException(404, "Вложение не найдено")
    name, provider_id, channel = names[index], meta["provider_id"], msg.channel_id
    occurrence = names[:index].count(name)
    section = (meta.get("archived_inline_sections") or {}).get(str(index))
    db.rollback()
    # This synchronous dependency runs outside the event loop and releases PostgreSQL before disk I/O.
    try:
        path = archived_image(channel, provider_id, index, name, section)
    except (sqlite3.OperationalError, OSError):
        path = None
    if section and path is None:
        raise HTTPException(503, "Локальная копия изображения временно недоступна")
    if preview and path is None:
        from app.services.mail_jobs import queue_images
        queue_images(db, channel, provider_id)
        db.commit()
        raise HTTPException(503, "Миниатюра готовится", headers={"Retry-After": "3"})
    mime = (meta.get("image_mime_types") or {}).get(str(index)) or mimetypes.guess_type(name)[0]
    return name, provider_id, occurrence, path, preview, mime


@router.get("/messages/{message_id}/attachments/{index}")
async def download_mail_attachment(info=Depends(mail_attachment_info), value: str = Depends(gmail_setting)):
    from app.integrations.mail_import import attachment_data

    name, provider_id, occurrence, path, preview, mime = info
    if preview and path:
        from app.services.mail_images import thumbnail
        return await asyncio.to_thread(thumbnail, path, preview)
    inline = mime in {"image/jpeg", "image/png", "image/webp", "image/gif", "image/avif", "image/bmp", "image/x-icon", "image/vnd.microsoft.icon"}
    media_type = mime if inline else "application/octet-stream"
    headers = {
        "Content-Disposition": ("inline" if inline else "attachment") + "; filename*=UTF-8''" + quote(name, safe=""),
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
    }
    if path:
        return FileResponse(path, media_type=media_type, headers=headers)
    async with mailbox(value) as gmail:
        data = await attachment_data(gmail, provider_id, name, occurrence)
    return Response(data, media_type=media_type, headers=headers)
