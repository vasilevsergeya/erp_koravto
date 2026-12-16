"""Resolve a buyer to existing CRM conversations, never to a partial phone or a name."""

import phonenumbers
from sqlalchemy import and_, cast, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB

from app.integrations.onec import exact_phone
from app.models import Conversation, CustomerIdentity, Message
from app.services.mail_dialogs import channel_links, connected_channel
from app.services.onec_customers import connection_settings


def contacts(order):
    # Older 1C extensions only return contact fields from the shipping address.
    emails = {s.strip().casefold() for s in order.client_emails or [] if "@" in s}
    phones = set()
    for raw in order.client_phones or []:
        number = raw.strip()
        if number.startswith("00"):
            number = "+" + number[2:]
        if phone := exact_phone(number):
            phones.add(phone)
    if not emails and not phones:
        if "@" in order.recipient.email:
            emails.add(order.recipient.email.strip().casefold())
        raw = order.recipient.phone.strip()
        number = "+" + raw[2:] if raw.startswith("00") else raw
        if phone := exact_phone(number):
            phones.add(phone)
        elif number and order.country and not number.startswith("+"):
            # Only the delivery phone has a known country. Never match a suffix.
            try:
                local = phonenumbers.parse(number, order.country.upper())
                if phonenumbers.is_valid_number_for_region(local, order.country.upper()):
                    phones.add(phonenumbers.format_number(local, phonenumbers.PhoneNumberFormat.E164))
            except phonenumbers.NumberParseException:
                pass
    return emails, phones


def whatsapp_by_email(db, emails, fingerprint):
    """Same single-account, current 1C snapshot rule as mail_dialogs.channel_links.
    Works even when no email conversation exists for the buyer.
    """
    if not emails:
        return set()
    account = Conversation.onec_clients[0]
    addresses = func.coalesce(account["emails"], cast([], JSONB)).op("||")(
        func.jsonb_build_array(account["email"], account["matched_email"])
    )
    address = func.jsonb_array_elements_text(addresses).table_valued("value")
    matched = select(1).select_from(address).where(
        func.lower(func.btrim(address.c.value)).in_(emails)
    ).correlate(Conversation).exists()
    query = select(Conversation.id).where(
        Conversation.chat_type == "whatsapp",
        Conversation.onec_config == fingerprint,
        Conversation.onec_checked_at.is_not(None),
        Conversation.onec_phone != "",
        Conversation.onec_phone == func.regexp_replace(Conversation.phone, "[^0-9]", "", "g"),
        func.jsonb_array_length(Conversation.onec_clients) == 1,
        matched,
    )
    return set(db.scalars(query))


def order_dialogs(db, order):
    emails, phones = contacts(order)
    if not emails and not phones:
        return []
    mailbox = connected_channel(db)
    fingerprint = connection_settings(db)[1]
    by_email = whatsapp_by_email(db, emails, fingerprint)
    mail = and_(Conversation.chat_type == "email", Conversation.channel_id == mailbox)
    wa = Conversation.chat_type == "whatsapp"
    customers = select(CustomerIdentity.customer_id).where(or_(
        and_(CustomerIdentity.type == "email", CustomerIdentity.value.in_(emails),
             CustomerIdentity.verified),
        and_(CustomerIdentity.type == "phone", CustomerIdentity.value.in_(phones)),
    ))
    active = select(Message.id).where(
        Message.conversation_id == Conversation.id,
        Message.direction.in_(("in", "out")),
        Message.is_private_note.is_(False),
        Message.author_type != "system",
    ).exists()
    digits = {n[1:] for n in phones}
    matching = or_(
        Conversation.id.in_(by_email),
        and_(mail, Conversation.chat_id.in_(emails)),
        and_(wa, or_(Conversation.phone.in_(phones | digits), Conversation.chat_id.in_(digits))),
        Conversation.customer_id.in_(customers),
    )
    query = select(Conversation.id, Conversation.chat_type, Conversation.chat_id,
                   Conversation.name, Conversation.phone).where(or_(mail, wa), active)
    direct = list(db.execute(query.where(matching)))
    if not direct:
        return []
    # Apply the same cross-channel links as the mail/WhatsApp header, including
    # customer cards whose second channel has a different contact address.
    linked = channel_links(db, direct, fingerprint) if mailbox else {}
    rows = {row.id: row for row in direct}
    more = {item["id"] for links in linked.values() for item in links} - rows.keys()
    if more:
        rows.update((row.id, row) for row in db.execute(query.where(Conversation.id.in_(more))))
    result = []
    for row in rows.values():
        label = row.chat_id if row.chat_type == "email" else " · ".join(
            dict.fromkeys(v for v in (row.name, row.phone or row.chat_id) if v)
        )
        result.append({"id": row.id, "channel": row.chat_type, "label": label})
    return sorted(result, key=lambda x: (x["channel"], x["label"], x["id"]))
