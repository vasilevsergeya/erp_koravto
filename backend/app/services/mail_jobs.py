"""Retry Gmail side effects after the corresponding ERP transaction commits."""
import asyncio
import logging
import uuid

from sqlalchemy import select, text

from app.core.db import SessionLocal
from app.core.settings import direct_secret
from app.integrations.gmail import BASE, GmailError
from app.integrations.gmail_imap import GmailImapMailbox
from app.models import Message
from app.services.mail_images import api_images, image_metadata, imap_images, save_images

log = logging.getLogger("crm")


def queue_images(db, channel, ident):
    db.execute(text("""INSERT INTO gmail_jobs(channel,provider_id,kind) VALUES(:c,:p,'images')
        ON CONFLICT DO NOTHING"""), {"c":channel,"p":ident})


def queue_read_state(db, channel, ident, unread):
    db.execute(text("""INSERT INTO gmail_jobs(channel,provider_id,kind,unread)
        VALUES(:c,:p,'seen',:u) ON CONFLICT(channel,provider_id,kind) DO UPDATE
        SET unread=excluded.unread, revision=gmail_jobs.revision+1, due_at=now(), attempts=0,
        last_error=NULL"""), {"c":channel,"p":ident,"u":unread})


def change_imap_flag(client, info, mailbox, ident, unread):
    ids = client.search(["X-GM-MSGID", str(int(ident, 16))])
    if ids:
        method = client.remove_flags if unread else client.add_flags
        method(ids, [b"\\Seen"], silent=True)


async def change_read_state(gmail, ident, unread):
    if isinstance(gmail, GmailImapMailbox):
        await gmail.write(change_imap_flag, ident, unread)
    else:
        key = "addLabelIds" if unread else "removeLabelIds"
        response = await gmail.client.post(f"{BASE}/messages/{ident}/modify",
                                           headers=gmail.auth, json={key:["UNREAD"]})
        if response.status_code != 404:
            response.raise_for_status()


def claim():
    from app.services.mail_dialogs import connected_channel
    with SessionLocal.begin() as db:
        channel = connected_channel(db)
        if not channel:
            return None
        row = db.execute(text("""WITH candidate AS (
            SELECT channel,provider_id,kind FROM gmail_jobs WHERE channel=:c AND due_at<=now()
            AND (lease_until IS NULL OR lease_until<now()) ORDER BY (kind='seen') DESC,due_at
            FOR UPDATE SKIP LOCKED LIMIT 1)
            UPDATE gmail_jobs j SET lease_id=:lease, lease_until=now()+interval '2 minutes'
            FROM candidate k WHERE (j.channel,j.provider_id,j.kind)=(k.channel,k.provider_id,k.kind)
            RETURNING j.channel,j.provider_id,j.kind,j.unread,j.revision,j.lease_id"""),
            {"c":channel,"lease":str(uuid.uuid4())}).mappings().first()
        if not row:
            return None
        job = dict(row)
        job["credential"] = direct_secret(db, "gmail.credentials")
        return job


def mail_rows(channel, ident):
    return select(Message).where(Message.channel_id==channel, Message.mail_meta.is_not(None),
                                 Message.mail_meta["provider_id"].astext==ident)


def source_names(job):
    with SessionLocal() as db:
        msg = db.scalar(mail_rows(job["channel"],job["provider_id"]).limit(1))
        if not msg:
            return None
        meta = msg.mail_meta
        inline = meta.get("archived_inline_sections") or {}
        return [s for i,s in enumerate(meta.get("attachments") or []) if str(i) not in inline]


def finish(job, inline=(), error=None):
    where = "channel=:channel AND provider_id=:provider_id AND kind=:kind AND lease_id=:lease_id"
    with SessionLocal.begin() as db:
        version = db.scalar(text("SELECT revision FROM gmail_jobs WHERE "+where+" FOR UPDATE"), job)
        if version is None:
            return
        if version != job["revision"]:
            db.execute(text("UPDATE gmail_jobs SET lease_until=NULL,lease_id=NULL,due_at=now() WHERE "+where),job)
        elif error:
            db.execute(text("""UPDATE gmail_jobs SET attempts=attempts+1, last_error=:err,
                due_at=now()+make_interval(secs=>least(600,5*(attempts+1)*(attempts+1))),
                lease_until=NULL,lease_id=NULL WHERE """+where),{**job,"err":error})
        else:
            if inline:
                for msg in db.scalars(mail_rows(job["channel"],job["provider_id"]).with_for_update()):
                    msg.mail_meta = image_metadata(msg.mail_meta, inline)
            db.execute(text("DELETE FROM gmail_jobs WHERE "+where),job)


async def process(job):
    from app.api.mail import mailbox
    from app.services.mail_dialogs import channel_for
    ident = job["provider_id"]
    names = await asyncio.to_thread(source_names, job) if job["kind"] == "images" else None
    if job["kind"] == "images" and names is None:
        return []
    async with mailbox(job["credential"]) as gmail:
        if channel_for(await gmail.address()) != job["channel"]:
            raise GmailError("mailbox_changed")
        if job["kind"] == "seen":
            await change_read_state(gmail, ident, job["unread"])
            return []
        if isinstance(gmail,GmailImapMailbox):
            images = await gmail.run(imap_images,ident,names)
        else:
            images = await api_images(gmail,ident,names)
    return await asyncio.to_thread(save_images,job["channel"],ident,images or [])


async def run_mail_jobs():
    while True:
        try:
            job = await asyncio.to_thread(claim)
            if job is None:
                await asyncio.sleep(3)
                continue
            try:
                inline = await process(job)
            except Exception as exc:
                await asyncio.to_thread(finish,job,error=type(exc).__name__)
                log.warning("gmail.job_retry", extra={"error_type":type(exc).__name__})
            else:
                await asyncio.to_thread(finish,job,inline)
        except Exception as exc:
            log.warning("gmail.jobs_wait",extra={"error_type":type(exc).__name__})
            await asyncio.sleep(5)
