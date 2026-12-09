"""Mirror Gmail into the same conversations managers use for tasks, drafts and translation."""
import asyncio
import hashlib
import logging
import time
from datetime import datetime, timezone

from sqlalchemy import cast, func, or_, select, true
from sqlalchemy.dialects.postgresql import JSONB

from app.core.db import SessionLocal
from app.core.settings import direct_secret
from app.models import AuditEvent, Conversation, Customer, CustomerIdentity, MailPhoneMatch, MailSync, Message, now, uid
from app.services.customers import structure_lock
from app.services.outbox import emit

log = logging.getLogger("crm")


def channel_for(address):
    return "gmail:" + hashlib.sha256(address.strip().casefold().encode()).hexdigest()


def contact_dialog(db, channel, contact, at):
    email = contact["email"].strip().casefold()
    conversation = db.scalar(select(Conversation).where(
        Conversation.channel_id == channel, Conversation.chat_id == email).with_for_update())
    if conversation:
        return conversation
    identity = db.scalar(select(CustomerIdentity).where(
        CustomerIdentity.type == "email", CustomerIdentity.value == email))
    if identity:
        customer = db.get(Customer, identity.customer_id)
    else:
        customer = Customer(name=(contact.get("name") or email)[:200])
        db.add(customer)
        db.flush()
        identity = CustomerIdentity(customer_id=customer.id, type="email", value=email, source="gmail", verified=False)
        db.add(identity)
        db.flush()
    conversation = Conversation(chat_type="email", channel_id=channel, chat_id=email,
                                name=(contact.get("name") or email)[:200], ai_mode="draft",
                                assignee_id=customer.default_owner_id, customer_id=customer.id,
                                customer_identity_id=identity.id, created_at=at, updated_at=at,
                                state="waiting_customer")
    db.add(conversation)
    db.flush()
    return conversation


def latest_delivered_mail(db, dialog_id):
    gmail_id = Message.mail_meta["provider_id"].astext
    return db.scalar(select(Message).where(
        Message.conversation_id == dialog_id, ~Message.deleted, ~Message.is_private_note,
        Message.author_type != "system",
        or_(Message.direction == "in", (Message.direction == "out") &
            Message.status.in_(("sent", "delivered", "read"))),
    ).order_by(
        Message.timeline_at.desc(),
        # IMAP dates have second precision. Gmail's hexadecimal IDs order ties across pages.
        func.length(gmail_id).desc().nulls_last(), gmail_id.desc().nulls_last(), Message.id.desc(),
    ).limit(1))


def clear_gmail_reply_flag(db, dialog, imported=None):
    """Caller holds the dialog lock. A later manual flag takes precedence over a delayed import."""
    from app.services.ai import supersede
    from app.services.response_state import refresh_unanswered

    if dialog.chat_type != "email" or not dialog.unread_count:
        return False
    last = latest_delivered_mail(db, dialog.id)
    if (last is None or last.direction != "out" or last.author_type != "external"
            or (imported is not None and last.id != imported.id) or last.reply_acknowledged):
        return False
    manual = select(AuditEvent.id).where(
        AuditEvent.target == dialog.id, AuditEvent.action == "conversation.requires_reply",
        AuditEvent.created_at >= last.timeline_at,
    ).exists()
    if db.scalar(select(manual)):
        return False
    last.reply_through_seq = dialog.answered_seq = dialog.inbound_seq
    last.reply_acknowledged = True
    refresh_unanswered(db, dialog)
    supersede(db, dialog.id, "manual_reply")
    return True


def import_letter(db, channel, address, letter, live):
    from app.services.ai import queue_inbound
    from app.services.response_state import acknowledge_reply

    at = datetime.fromtimestamp(letter["at"] / 1000, timezone.utc)
    from app.integrations.mail_delivery import local_message_id
    local_id = local_message_id(letter.get("rfc_id")) if letter["outgoing"] else None
    local = db.get(Message, local_id) if local_id else None
    if local and local.channel_id == channel and local.send_started_at and not local.is_private_note:
        original = db.get(Conversation, local.conversation_id)
        recipient = (local.mail_meta or {}).get("recipient") or (local.mail_meta or {}).get("reply_to") or original.chat_id
        if recipient.casefold() in {c["email"].casefold() for c in letter["contacts"]}:
            letter = {**letter, "contacts": [{"email": original.chat_id, "name": original.name}]}
    for contact in letter["contacts"]:
        dialog = contact_dialog(db, channel, contact, at)
        ext = "mail:" + hashlib.sha256((dialog.chat_id + ":" + letter["provider_id"]).encode()).hexdigest()
        if db.scalar(select(Message.id).where(Message.channel_id == channel, Message.external_id == ext)):
            continue
        meta = {k: letter.get(k) for k in ("subject", "rfc_id", "references", "thread_id", "sender", "recipients", "attachments", "provider_id", "reply_to")}
        sent = letter["outgoing"]
        # Reconcile the Sent copy even if the worker lost its SMTP acknowledgement.
        existing = local
        if (existing and existing.conversation_id == dialog.id and existing.send_started_at
                and existing.author_type in ("user", "ai") and not existing.is_private_note):
            signature = (existing.mail_meta or {}).get("signature", "")
            existing.external_id, existing.mail_meta = ext, {**meta, "signature": signature}
            existing.status, existing.provider_at, existing.sent_at = "sent", at, at
            existing.next_attempt_at = existing.error_code = None
            acknowledge_reply(db, dialog, existing)
            continue
        msg = Message(id=uid(), conversation_id=dialog.id, channel_id=channel, external_id=ext,
                      direction="out" if sent else "in", author_type="external" if sent else "customer",
                      mail_meta=meta, body=letter["text"], created_at=at, provider_at=at,
                      sent_at=at if sent else None, status="sent" if sent else "inbound")
        db.add(msg)
        if live and not sent:
            from app.services.dialog_languages import remember_first_language
            remember_first_language(db, dialog, msg)
        if at < dialog.created_at:
            dialog.created_at = at
        dialog.updated_at = max(at, dialog.updated_at)
        if sent:
            clear_gmail_reply_flag(db, dialog, msg)
        elif (live or letter["unread"]) and latest_delivered_mail(db, dialog.id).id == msg.id:
            dialog.inbound_seq += 1
            msg.inbound_seq = dialog.inbound_seq
            dialog.unread_count += 1
            dialog.state = "waiting_us"
        if live and not sent and dialog.state == "waiting_us":
            queue_inbound(db, dialog.id)
        db.flush()


async def sync_page(recent):
    from app.api.mail import mailbox
    from app.integrations.mail_import import read_page

    with SessionLocal() as db:
        value = direct_secret(db, "gmail.credentials")
    if not value:
        return False
    digest = hashlib.sha256(value.encode()).hexdigest()
    async with mailbox(value) as gmail:
        address = (await gmail.address()).casefold()
        channel = channel_for(address)
        with SessionLocal() as db:
            record = db.get(MailSync, channel)
            original = dict(record.checkpoint) if record else {}
        state = original if original.get("credential") == digest else {}
        if not recent and state and not state.get("older"):
            return False
        start = state.get("started", time.time())
        letters, result = await read_page(gmail, address, state, recent)
    result = {**result, "started": start, "credential": digest}
    with SessionLocal() as db:
        structure_lock(db)
        if direct_secret(db, "gmail.credentials") != value:
            return False
        record = db.get(MailSync, channel, with_for_update=True, populate_existing=True)
        if (record.checkpoint if record else {}) != original:
            return False
        if not record:
            record = MailSync(channel_id=channel, mailbox=address, checkpoint={})
            db.add(record)
        for letter in sorted(letters, key=lambda m: (m["at"], m["provider_id"])):
            import_letter(db, channel, address, letter, recent and letter["at"] / 1000 >= start)
            if recent or letter["at"] / 1000 >= start:
                from app.services.mail_jobs import queue_images
                queue_images(db, channel, letter["provider_id"])
        record.checkpoint, record.updated_at = result, now()
        db.commit()
    if letters:
        emit()
    return bool(result.get("older") or result.get("poll_page"))


async def sync_loop():
    last_poll = 0.0
    while True:
        recent = time.monotonic() - last_poll >= 12
        try:
            more = await sync_page(recent)
            if recent:
                last_poll = time.monotonic()
            await asyncio.sleep(2 if more else 10)
        except Exception as exc:
            log.warning("gmail.sync_failed", extra={"error_type": type(exc).__name__})
            await asyncio.sleep(20)


def connected_channel(db):
    from app.integrations.gmail_imap import imap_credentials
    value = direct_secret(db, "gmail.credentials")
    if not value:
        return None
    imap = imap_credentials(value)
    if imap:
        return channel_for(imap.email)
    return db.scalar(select(MailSync.channel_id).where(
        MailSync.checkpoint["credential"].astext == hashlib.sha256(value.encode()).hexdigest()))


def channel_links(db, dialogs, fingerprint):
    """Find opposite-channel conversations by card or by exact 1C contact details."""
    mail_ids = [d.id for d in dialogs if d.chat_type == "email"]
    wa_ids = [d.id for d in dialogs if d.chat_type == "whatsapp"]
    if not (mail_ids or wa_ids):
        return {}
    configured = connected_channel(db)
    if not configured:
        return {}
    from sqlalchemy.orm import aliased
    mail, wa = aliased(Conversation), aliased(Conversation)
    scope = []
    if mail_ids:
        scope.append(mail.id.in_(mail_ids))
    if wa_ids:
        scope.append(wa.id.in_(wa_ids))
    pair = select(mail.id, wa.id, mail.chat_id, wa.name, wa.phone).where(
        mail.chat_type == "email", mail.channel_id == configured, wa.chat_type == "whatsapp",
        or_(*scope),
        select(Message.id).where(Message.conversation_id == wa.id, Message.direction.in_(("in","out")),
                                 ~Message.is_private_note).exists())
    direct = pair.select_from(mail).join(wa, mail.customer_id == wa.customer_id)
    email_identity = aliased(CustomerIdentity)
    verified_email = select(email_identity.id).where(
        email_identity.id == mail.customer_identity_id, email_identity.verified).exists()
    indirect = (pair.select_from(mail)
                .join(MailPhoneMatch, MailPhoneMatch.conversation_id == mail.id)
                .join(CustomerIdentity, CustomerIdentity.value == MailPhoneMatch.phone)
                .join(wa, wa.customer_id == CustomerIdentity.customer_id)
                .where(CustomerIdentity.type == "phone", MailPhoneMatch.config == fingerprint,
                       ~verified_email))
    # WhatsApp can have an exact 1C email even when 1C returns only a national phone number.
    account = wa.onec_clients[0]
    addresses = func.coalesce(account["emails"], cast([], JSONB)).op("||")(
        func.jsonb_build_array(account["email"], account["matched_email"])
    )
    address = func.jsonb_array_elements_text(addresses).table_valued("value")
    by_email = (pair.select_from(wa)
                .join(address, true())
                .join(mail, mail.chat_id == func.lower(func.btrim(address.c.value)))
                .where(wa.onec_config == fingerprint, wa.onec_checked_at.is_not(None),
                       wa.onec_phone != "",
                       wa.onec_phone == func.regexp_replace(wa.phone, "[^0-9]", "", "g"),
                       func.jsonb_array_length(wa.onec_clients) == 1, ~verified_email))
    ids = set(mail_ids + wa_ids)
    result = {}
    for mid, wid, email, name, phone in db.execute(direct.union(indirect, by_email)):
        if mid in ids:
            result.setdefault(mid, []).append({"id": wid, "label": name or phone, "channel": "whatsapp"})
        if wid in ids:
            result.setdefault(wid, []).append({"id": mid, "label": email, "channel": "email"})
    return result


async def deliver_mail(credential, channel, to, message_id, parent, body, file_info):
    from app.api.mail import mailbox
    from app.integrations.channels.wazzup import IntegrationError
    from app.integrations.mail_delivery import reply_message, rfc_message_id, submit
    from app.services.storage import read_file

    try:
        if not credential:
            raise IntegrationError("gmail_auth")
        async with mailbox(credential) as gmail:
            address = await gmail.address()
            if channel_for(address) != channel:
                raise IntegrationError("gmail_auth")
            attachment = None
            if file_info:
                filename, mime, key, storage = file_info
                attachment = filename, mime, await asyncio.to_thread(read_file, key, storage)
            recipient = parent.get("reply_to") or to
            letter = reply_message(address, recipient, rfc_message_id(message_id), parent, body, attachment)
            await submit(gmail, letter, parent.get("thread_id"))
    except IntegrationError:
        raise
    except Exception:
        raise IntegrationError("gmail_unavailable") from None
    return {"messageId": "submitted:" + message_id}
