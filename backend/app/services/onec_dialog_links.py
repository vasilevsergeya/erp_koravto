"""Individually approved WA → 1C invoice links. All 1C requests are reads."""

import asyncio
import re
from datetime import datetime
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import DDL, DateTime, ForeignKey, String, event, select, text
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core.db import Base, SessionLocal
from app.integrations.onec import OneCAdapter, OneCError, exact_phone
from app.models import Conversation, Customer, CustomerIdentity, Message, now
from app.services import onec_customers as cache
from app.services.customer_orders import recalculate
from app.services.customers import structure_lock


class ConversationOneCLink(Base):
    __tablename__ = "conversation_onec_links"
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True
    )
    customer_id: Mapped[str] = mapped_column(String(36))
    channel_id: Mapped[str] = mapped_column(String(100))
    chat_id: Mapped[str] = mapped_column(String(254))
    phone: Mapped[str] = mapped_column(String(100))
    config: Mapped[str] = mapped_column(String(64))
    invoice_id: Mapped[str] = mapped_column(String(36))
    number_1c: Mapped[str] = mapped_column(String(100))
    client_code: Mapped[str] = mapped_column(String(100))
    contact_type: Mapped[str] = mapped_column(String(8))
    contact_value: Mapped[str] = mapped_column(String(254))
    active: Mapped[bool] = mapped_column()
    reason: Mapped[str] = mapped_column(String(64))
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


# Merges and phone splits can use bulk SQL. Clear the previous buyer before any
# reader can see the new owner with their predecessor's cached orders.
for ddl in (
    """
    CREATE OR REPLACE FUNCTION invalidate_dialog_onec_link() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        UPDATE conversation_onec_links SET active=false, reason='owner_changed', checked_at=now()
        WHERE conversation_id=OLD.id;
        IF FOUND THEN
            NEW.onec_clients := '[]'::jsonb;
            NEW.onec_checked_at := NULL;
            NEW.onec_attempted_at := NULL;
            NEW.onec_next_at := NULL;
            NEW.onec_error := NULL;
        END IF;
        RETURN NEW;
    END;
    $$
    """,
    """
    CREATE TRIGGER invalidate_dialog_onec_link
    BEFORE UPDATE OF customer_id, customer_identity_id, phone, chat_id, channel_id, chat_type
    ON conversations FOR EACH ROW
    WHEN ((OLD.customer_id,OLD.customer_identity_id,OLD.phone,OLD.chat_id,OLD.channel_id,OLD.chat_type)
          IS DISTINCT FROM
          (NEW.customer_id,NEW.customer_identity_id,NEW.phone,NEW.chat_id,NEW.channel_id,NEW.chat_type))
    EXECUTE FUNCTION invalidate_dialog_onec_link()
    """,
):
    event.listen(
        ConversationOneCLink.__table__, "after_create", DDL(ddl).execute_if(dialect="postgresql")
    )


class Rejected(Exception):
    """Fixed codes only, safe for the operator's batch report."""


def _check_owner(db: Session, c: Conversation, link: ConversationOneCLink, config: str):
    if (
        c.chat_type != "whatsapp"
        or c.chat_id.endswith(("@g.us", "@broadcast"))
        or c.customer_id != link.customer_id
        or c.phone != link.phone
        or c.chat_id != link.chat_id
        or c.channel_id != link.channel_id
        or not c.customer_identity_id
        or config != link.config
    ):
        raise Rejected("owner_changed")
    owner = db.get(Customer, link.customer_id, populate_existing=True)
    identity = db.get(CustomerIdentity, c.customer_identity_id, populate_existing=True)
    phone = exact_phone(c.phone)
    if (
        not phone
        or not owner
        or owner.merged_into_id
        or not identity
        or not identity.verified
        or identity.type != "phone"
        or identity.customer_id != link.customer_id
        or identity.value != phone
    ):
        raise Rejected("unverified_phone")
    if link.contact_type == "phone":
        if link.contact_value != phone:
            raise Rejected("phone_mismatch")
        return
    email = link.contact_value
    if db.scalar(
        select(CustomerIdentity.id)
        .where(
            CustomerIdentity.type == "email",
            CustomerIdentity.value == email,
            CustomerIdentity.verified,
            CustomerIdentity.customer_id != link.customer_id,
        )
        .limit(1)
    ):
        raise Rejected("email_owner_conflict")
    bodies = db.scalars(
        select(Message.body).where(
            Message.conversation_id == c.id,
            Message.direction == "in",
            Message.author_type != "system",
            ~Message.deleted,
            ~Message.is_private_note,
            Message.body.icontains(email, autoescape=True),
        )
    )
    address = re.compile(r"(?<![\w.+-])" + re.escape(email) + r"(?![\w-]|\.[\w-])", re.I)
    if not any(address.search(body) for body in bodies):
        raise Rejected("missing_inbound_email")


def _phones(values):
    if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
        raise Rejected("missing_buyer_contacts")
    result = set()
    for raw in values:
        value = raw.strip()
        number = exact_phone("+" + value[2:] if value.startswith("00") else value)
        if number:
            result.add(number)
    return result


def _has_invoice(account, link, day):
    matched = [
        order
        for order in account.get("orders", [])
        if order.get("number_1c", "").strip() == link.number_1c and order.get("date", "") == day
    ]
    if len(matched) != 1:
        return False
    uid = matched[0].get("order_id")
    return not uid or uid.lower() == link.invoice_id


async def _verify(values, link: ConversationOneCLink) -> dict:
    from app.api.onec_orders import fetch_connected

    try:
        # Called in the dedicated 1C lookup executor, or by the operator's sync script.
        invoice = fetch_connected(values, {"id": link.invoice_id})
    except HTTPException as error:
        if error.status_code == 404:
            raise Rejected("invoice_not_found") from None
        raise OneCError("unavailable") from None
    if not isinstance(invoice, dict) or any(
        not isinstance(invoice.get(k), str) or not invoice[k].strip()
        for k in ("id", "number", "client_code", "date")
    ):
        raise Rejected("incomplete_invoice")
    if (
        invoice["id"].lower() != link.invoice_id
        or invoice["number"].strip() != link.number_1c
        or invoice["client_code"].strip() != link.client_code
    ):
        raise Rejected("invoice_owner_changed")
    day = invoice["date"][:10]
    field = "client_phones" if link.contact_type == "phone" else "client_emails"
    contacts = invoice.get(field)
    if not isinstance(contacts, list) or not all(isinstance(s, str) for s in contacts):
        raise Rejected("missing_buyer_contacts")
    phone = exact_phone(link.phone)
    adapter = OneCAdapter(*values)
    # Legacy 1C searches by suffix. Only full international numbers are evidence.
    by_phone = [
        account
        for account in await adapter.customers(phone)
        if phone in _phones(account.get("phones", []))
    ]
    if len(by_phone) > 1 or (by_phone and not _has_invoice(by_phone[0], link, day)):
        raise Rejected("phone_conflict")
    if link.contact_type == "phone":
        if phone not in _phones(contacts) or not by_phone:
            raise Rejected("phone_not_confirmed")
        account = by_phone[0]
    else:
        email = link.contact_value
        if email not in {s.strip().lower() for s in contacts}:
            raise Rejected("email_not_on_invoice")
        by_email = await adapter.customers_by_email(email)
        if len(by_email) != 1:
            raise Rejected("email_not_unique")
        account = by_email[0]
        if email not in {
            v.strip().lower() for v in [account.get("email", ""), *account.get("emails", [])]
        }:
            raise Rejected("email_not_confirmed")
        if by_phone and (
            phone not in _phones(account.get("phones", []))
            or phone not in _phones(invoice.get("client_phones") or [])
        ):
            raise Rejected("phone_conflict")
    if not _has_invoice(account, link, day):
        raise Rejected("invoice_not_in_account")
    if (
        invoice.get("counterparty_id")
        and account.get("counterparty_id") != invoice["counterparty_id"]
    ):
        raise Rejected("counterparty_changed")
    return account


def _store(db, c, link, account, config, reason=""):
    at = now()
    link.active, link.reason, link.checked_at = account is not None, reason, at
    c.onec_phone, c.onec_config = cache.lookup_phone(c), config
    c.onec_checked_at = c.onec_attempted_at = at
    c.onec_clients = [account] if account is not None else []
    c.onec_error, c.onec_next_at = None, at + cache.TTL
    recalculate(db, c.customer_id)
    db.commit()


async def refresh_dialog_link(db, c, link, values, fingerprint):
    """Called under the same advisory lock as the ordinary per-dialog refresh."""
    reason = link.reason
    account = None
    transient = None
    if link.active:
        try:
            _check_owner(db, c, link, fingerprint)
            account = await _verify(values, link)
        except Rejected as error:
            reason = str(error)
        except OneCError as error:
            if error.code in ("invalid_response", "invalid_phone"):
                reason = "invalid_response"
            else:
                transient = error.code
    # Never hold the conversation row over 1C I/O. Re-read changes by merge/split.
    structure_lock(db)
    db.refresh(c, with_for_update=True)
    db.refresh(link, with_for_update=True)
    _, current = cache.connection_settings(db)
    if not link.active:
        reason, account, transient = link.reason, None, None
    else:
        try:
            _check_owner(db, c, link, current)
        except Rejected as error:
            reason, account, transient = str(error), None, None
    if transient:
        c.onec_error, c.onec_attempted_at = transient, now()
        c.onec_next_at = now() + cache.ERROR_TTL
        db.commit()
    else:
        _store(db, c, link, account, current, reason)
    return cache.customer_snapshot(c, db)


def activate_dialog_link(
    conversation_id,
    invoice_id,
    number_1c,
    client_code,
    contact_type,
    contact_value,
    *,
    expected_customer_id,
    expected_phone,
    expected_chat_id,
    dry_run=True,
) -> str:
    """Admin batch only, one explicitly reviewed dialog. No identity or 1C writes."""
    try:
        cid = str(UUID(str(conversation_id)))
        doc = str(UUID(str(invoice_id)))
        customer = str(UUID(str(expected_customer_id)))
    except ValueError:
        return "invalid_id"
    if (
        not isinstance(dry_run, bool)
        or contact_type not in ("email", "phone")
        or not all(
            isinstance(v, str) and v.strip() and len(v) <= 100 for v in (number_1c, client_code)
        )
        or not isinstance(contact_value, str)
    ):
        return "invalid_input"
    value = contact_value.strip().lower()
    if contact_type == "phone":
        value = exact_phone(value)
    elif len(value) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
        return "invalid_email"
    with SessionLocal() as db:
        if not db.scalar(
            text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": "onec:" + cid},
        ):
            return "busy"
        c = db.get(Conversation, cid)
        if not c:
            return "not_found"
        values, fingerprint = cache.connection_settings(db)
        if not all(values):
            return "not_configured"
        params = dict(
            conversation_id=cid,
            customer_id=customer,
            phone=expected_phone,
            chat_id=expected_chat_id,
            channel_id=c.channel_id,
            config=fingerprint,
            invoice_id=doc,
            number_1c=number_1c.strip(),
            client_code=client_code.strip(),
            contact_type=contact_type,
            contact_value=value,
        )
        existing = db.get(ConversationOneCLink, cid)
        if existing and (
            not existing.active or any(getattr(existing, k) != v for k, v in params.items())
        ):
            return "existing_link_conflict"
        link = existing or ConversationOneCLink(**params)
        try:
            _check_owner(db, c, link, fingerprint)
            account = asyncio.run(_verify(values, link))
            if not structure_lock(db, wait=False):
                return "busy"
            db.refresh(c, with_for_update=True)
            _, current = cache.connection_settings(db)
            _check_owner(db, c, link, current)
            if existing:
                db.refresh(existing)
                return "already_linked" if existing.active else "existing_link_conflict"
            if dry_run:
                return "ready"
            db.add(link)
            _store(db, c, link, account, current)
            return "linked"
        except Rejected as error:
            return str(error)
        except OneCError as error:
            return error.code
