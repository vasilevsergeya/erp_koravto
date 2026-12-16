"""Resolve a buyer to existing CRM conversations, never to a partial phone or a name."""

from collections import defaultdict

import phonenumbers
from sqlalchemy import and_, cast, func, or_, select, true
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
        recipient = getattr(order, "recipient", None)
        email = recipient.email if recipient else order.recipient_email
        if "@" in email:
            emails.add(email.strip().casefold())
        raw = (recipient.phone if recipient else order.recipient_phone).strip()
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
        return []
    account = Conversation.onec_clients[0]
    addresses = func.coalesce(account["emails"], cast([], JSONB)).op("||")(
        func.jsonb_build_array(account["email"], account["matched_email"])
    )
    address = func.jsonb_array_elements_text(addresses).table_valued("value")
    email = func.lower(func.btrim(address.c.value))
    query = select(Conversation.id, email).select_from(Conversation).join(address, true()).where(
        Conversation.chat_type == "whatsapp",
        Conversation.onec_config == fingerprint,
        Conversation.onec_checked_at.is_not(None),
        Conversation.onec_phone != "",
        Conversation.onec_phone == func.regexp_replace(Conversation.phone, "[^0-9]", "", "g"),
        func.jsonb_array_length(Conversation.onec_clients) == 1,
        email.in_(emails),
    )
    return db.execute(query)


def order_dialogs(db, order):
    return register_dialogs(db, [order]).get(order.id, [])


def register_dialogs(db, orders):
    """Match the whole page by buyer, with the same contact rules as the order card."""
    emails, phones = defaultdict(set), defaultdict(set)
    for order in orders:
        addresses, numbers = contacts(order)
        for email in addresses:
            emails[email].add(order.id)
        for phone in numbers:
            phones[phone].add(order.id)
    if not emails and not phones:
        return {}

    mailbox = connected_channel(db)
    fingerprint = connection_settings(db)[1]
    by_dialog, by_customer = defaultdict(set), defaultdict(set)
    for dialog_id, email in whatsapp_by_email(db, list(emails), fingerprint):
        by_dialog[dialog_id].update(emails[email])
    identities = select(CustomerIdentity.customer_id, CustomerIdentity.value).where(or_(
        and_(CustomerIdentity.type == "email", CustomerIdentity.value.in_(list(emails)),
             CustomerIdentity.verified),
        and_(CustomerIdentity.type == "phone", CustomerIdentity.value.in_(list(phones))),
    ))
    for customer_id, value in db.execute(identities):
        by_customer[customer_id].update(emails.get(value) or phones[value])

    mail = and_(Conversation.chat_type == "email", Conversation.channel_id == mailbox)
    wa = Conversation.chat_type == "whatsapp"
    active = select(Message.id).where(
        Message.conversation_id == Conversation.id,
        Message.direction.in_(("in", "out")),
        Message.is_private_note.is_(False),
        Message.author_type != "system",
        Message.deleted.is_(False),
    ).exists()
    digits = {n[1:] for n in phones}
    matching = or_(
        Conversation.id.in_(list(by_dialog)),
        and_(mail, Conversation.chat_id.in_(list(emails))),
        and_(wa, or_(Conversation.phone.in_(phones.keys() | digits), Conversation.chat_id.in_(digits))),
        Conversation.customer_id.in_(list(by_customer)),
    )
    query = select(Conversation.id, Conversation.chat_type, Conversation.chat_id,
                   Conversation.name, Conversation.phone, Conversation.customer_id).where(
        or_(mail, wa), active
    )
    direct = list(db.execute(query.where(matching)))
    if not direct:
        return {}
    # Expand only the direct matches. A shared secondary channel must never mix buyers.
    linked = channel_links(db, direct, fingerprint) if mailbox else {}
    rows = {r.id: r for r in direct}
    more = {item["id"] for links in linked.values() for item in links} - rows.keys()
    if more:
        rows.update((r.id, r) for r in db.execute(query.where(Conversation.id.in_(more))))
    result = defaultdict(dict)
    for row in direct:
        targets = by_dialog[row.id] | by_customer[row.customer_id]
        if row.chat_type == "email":
            targets.update(emails.get(row.chat_id, ()))
        else:
            targets.update(phones.get("+" + row.phone.removeprefix("+"), ()))
            targets.update(phones.get("+" + row.chat_id, ()))
        for order_id in targets:
            result[order_id][row.id] = row
            for other in linked.get(row.id, ()):
                if other["id"] in rows:
                    result[order_id][other["id"]] = rows[other["id"]]
    return {key: dialog_labels(group.values()) for key, group in result.items()}


def dialog_labels(rows):
    result = []
    for row in rows:
        label = row.chat_id if row.chat_type == "email" else " · ".join(
            dict.fromkeys(v for v in (row.name, row.phone or row.chat_id) if v)
        )
        result.append({"id": row.id, "channel": row.chat_type, "label": label})
    return sorted(result, key=lambda x: (x["channel"], x["label"], x["id"]))
