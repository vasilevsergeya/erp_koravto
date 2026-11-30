import asyncio
import logging
import re
from collections import defaultdict
from datetime import timedelta

import httpx
from sqlalchemy import func, select, tuple_

from app.core.db import SessionLocal
from app.core.settings import get_setting
from app.integrations.onec import exact_phone
from app.integrations.shopify_checkouts import SHOP, TOKEN_KEY, checkout_values, read_page
from app.models import (
    Conversation,
    Customer,
    CustomerIdentity,
    CustomerOneCLink,
    ShopifyCheckout,
    ShopifySync,
    now,
)
from app.services.customers import event, phone_identity, publish_customers, structure_lock, touch
from app.services.onec_customers import connection_settings

log = logging.getLogger("crm")
INTERVAL = timedelta(minutes=10)


def phone_key(raw, country=""):
    if not raw:
        return ""
    raw = raw.strip()
    if raw.startswith("00"):
        raw = "+" + raw[2:]
    return phone_identity(raw, country or None)[0] or exact_phone(raw)


def onec_contacts(db):
    """Only unambiguous card snapshots and explicitly linked counterparties can identify a buyer."""
    index = defaultdict(set)
    settings, fingerprint = connection_settings(db)
    if not all(settings):
        return index
    queries = [
        (
            Conversation.customer_id,
            Conversation.onec_clients[0],
            (
                Conversation.onec_config == fingerprint,
                Conversation.customer_id.is_not(None),
                Conversation.onec_checked_at.is_not(None),
                func.jsonb_array_length(Conversation.onec_clients) == 1,
                Conversation.onec_phone
                == func.regexp_replace(Conversation.phone, "[^0-9]", "", "g"),
            ),
        ),
        (
            CustomerOneCLink.customer_id,
            CustomerOneCLink.snapshot,
            (
                CustomerOneCLink.config == fingerprint,
                ~CustomerOneCLink.excluded,
                CustomerOneCLink.snapshot.is_not(None),
            ),
        ),
    ]
    for owner, account, conditions in queries:
        fields = ("email", "matched_email", "emails", "matched_phone", "phones")
        query = select(owner, *(account[f] for f in fields)).where(*conditions)
        for cid, email, matched_email, emails, matched_phone, phones in db.execute(query):
            for value in [email, matched_email, *(emails or [])]:
                if value and value.strip():
                    index["email", value.strip().lower()].add(cid)
            for value in [matched_phone, *(phones or [])]:
                normalized = phone_key(value)
                if normalized:
                    index["phone", normalized].add(cid)
    return index


def link_buyer(db, cart, snapshot):
    source = "shopify" if cart.project == "fuelparts" else "korean_parts"
    keys = []
    if (
        cart.email
        and len(cart.email) <= 254
        and re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", cart.email)
    ):
        keys.append(("email", cart.email))
    phone = phone_key(cart.phone, cart.country)
    if phone:
        keys.append(("phone", phone))
    if cart.project == "fuelparts" and cart.shopify_customer_id:
        keys.append(("shopify_customer", SHOP + "/" + cart.shopify_customer_id))
    if not keys:
        if not any([cart.buyer, cart.email, cart.phone]):
            cart.match_state = "linked" if cart.customer_id else "no_contact"
            return
        domain = SHOP if cart.project == "fuelparts" else "korean.parts"
        keys.append((source + "_checkout", domain + "/" + str(cart.id)))

    found = db.scalars(
        select(CustomerIdentity).where(
            tuple_(CustomerIdentity.type, CustomerIdentity.value).in_(keys)
        )
    ).all()
    owners = {row.customer_id for row in found}
    for key in keys:
        owners.update(snapshot.get(key, ()))
    if len(owners) > 1:
        cart.customer_id, cart.match_state = None, "conflict"
        return
    customer_id = next(iter(owners), cart.customer_id)
    customer = db.get(Customer, customer_id) if customer_id else None
    if customer is None:
        customer = Customer(
            name=(cart.buyer or cart.email or cart.phone)[:200], country=cart.country, customer_type="cart"
        )
        db.add(customer)
        db.flush()
        event(db, customer, None, "created", {"source": source})
    existing = {(row.type, row.value) for row in found}
    for kind, value in keys:
        if (kind, value) not in existing:
            db.add(
                CustomerIdentity(
                    customer_id=customer.id,
                    type=kind,
                    value=value,
                    source=source,
                    verified=kind == "phone",
                )
            )
    if set(keys) - existing:
        touch(customer)
    cart.customer_id, cart.match_state = customer.id, "linked"


def save_checkouts(db, rows, revisit=False):
    if not rows and not revisit:
        return
    structure_lock(db)
    snapshot = onec_contacts(db)
    for row in rows:
        checkout_id = int(row["id"])
        cart = db.get(ShopifyCheckout, ("fuelparts", checkout_id))
        values = checkout_values(row)
        if cart is None:
            cart = ShopifyCheckout(project="fuelparts", id=checkout_id, match_state="pending")
            db.add(cart)
        elif cart.updated_at > values["updated_at"]:
            continue
        for key, value in values.items():
            setattr(cart, key, value)
        link_buyer(db, cart, snapshot)
    if revisit:
        for cart in db.scalars(
            select(ShopifyCheckout).where(ShopifyCheckout.match_state == "conflict")
        ):
            link_buyer(db, cart, snapshot)


def sync_page():
    # This row lock serializes imports. The shared CRM identity lock is taken only after HTTP.
    with SessionLocal() as db:
        state = db.scalar(
            select(ShopifySync)
            .where(ShopifySync.shop == SHOP, ShopifySync.next_run <= now())
            .with_for_update(skip_locked=True)
        )
        if not state:
            return 15
        token = get_setting(db, TOKEN_KEY, "")
        if not token:
            state.error, state.next_run = "not_configured", now() + timedelta(seconds=30)
            db.commit()
            return 30
        until = state.window_end or now()
        try:
            rows, cursor = read_page(token, state.phase, state.cursor, state.synced_through, until)
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            code = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
            state.error = "access" if code in (401, 403) else "shopify"
            if code == 400 and state.cursor:
                state.cursor = None  # Re-read this phase if a saved Shopify cursor expires.
            state.next_run = now() + timedelta(minutes=1)
            db.commit()
            log.warning(
                "shopify.checkout_read_failed",
                extra={"error_type": str(code or type(exc).__name__)},
            )
            return 60
        finished = not cursor and state.phase == "closed"
        save_checkouts(db, rows, revisit=finished)
        state.cursor, state.error, state.window_end = cursor, None, until
        if finished:
            state.phase, state.synced_through, state.window_end = "open", until, None
        elif not cursor:
            state.phase = "closed"
        state.next_run = now() + (INTERVAL if finished else timedelta(0))
        db.commit()
    if rows:
        publish_customers()
    return 15 if finished else 0.6


async def sync_loop():
    while True:
        try:
            delay = await asyncio.to_thread(sync_page)
        except Exception as exc:
            log.warning("shopify.checkout_sync_failed", extra={"error_type": type(exc).__name__})
            delay = 60
        await asyncio.sleep(delay)
