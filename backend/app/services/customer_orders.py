"""Count eligible 1C orders across confirmed counterparties of one CRM customer."""

import asyncio
import logging
from datetime import timedelta

from sqlalchemy import select

from app.core.db import SessionLocal
from app.integrations.onec import OneCAdapter, OneCError
from app.models import Conversation, Customer, CustomerOneCLink, now
from app.services.onec_customers import connection_settings, lookup_phone

log = logging.getLogger("crm")


def eligible_total(accounts, manual):
    if not accounts:
        return None
    rows = []
    known_numbers = set()
    years: dict[str, set[str]] = {}
    invoices_by_id = {}
    for owner, account in accounts.items():
        # Older 1C responses expose the same non-cancelled orders as numbers only.
        details = account.get("orders")
        if details is None:
            details = [{"number": number} for number in account["realizations"]]
        elif len(details) != len(account["realizations"]):
            return None
        for order in details:
            number = order["number"].strip()
            if not number or not all(
                type(order.get(key, False)) is bool for key in ("cancelled", "fully_returned")
            ):
                return None
            invoice = (order.get("number_1c") or "").strip().casefold()
            year = (order.get("date") or "")[:4]
            order_id = (order.get("order_id") or "").strip()
            known_numbers.add(number.casefold())
            if invoice:
                known_numbers.add(invoice)
                if year:
                    years.setdefault(invoice, set()).add(year)
                if order_id and (year or order_id not in invoices_by_id):
                    invoices_by_id[order_id] = (invoice, year)
            rows.append((owner, number, order_id, invoice, year, order))

    orders: dict[tuple, bool] = {}
    key: tuple
    for owner, number, order_id, invoice, year, order in rows:
        # A phone and an email can identify the same invoice without a shared account ID.
        if order_id in invoices_by_id:
            invoice, year = invoices_by_id[order_id]
        if invoice:
            # 1C restarts numbering annually. Older snapshots may lack the date.
            if not year and len(years.get(invoice, ())) == 1:
                year = next(iter(years[invoice]))
            key = ("invoice", invoice, year)
        elif order_id:
            key = ("id", order_id)
        else:
            key = ("legacy", owner, number)
        # A stale duplicate must not bring a cancelled or fully returned order back.
        eligible = not (order.get("cancelled", False) or order.get("fully_returned", False))
        orders[key] = orders.get(key, True) and eligible
    manual_numbers = {n.strip().casefold() for n in manual if n.strip()}
    return sum(orders.values()) + len(manual_numbers - known_numbers)


def recalculate(db, customer_id):
    if not customer_id:
        return
    profile = db.scalar(select(Customer).where(Customer.id == customer_id).with_for_update())
    if not profile or profile.merged_into_id:
        return
    settings, fingerprint = connection_settings(db)
    conversations = db.scalars(
        select(Conversation)
        .where(Conversation.customer_id == customer_id)
        .order_by(Conversation.onec_checked_at.asc().nullsfirst(), Conversation.id)
    )
    links = db.scalars(
        select(CustomerOneCLink).where(
            CustomerOneCLink.customer_id == customer_id, CustomerOneCLink.config == fingerprint
        )
    )
    profile.order_count = (
        count_from_snapshots(profile, conversations, links, fingerprint) if all(settings) else None
    )
    profile.order_config = fingerprint


def count_from_snapshots(profile, conversations, links, fingerprint):
    """Use confirmed snapshots for one profile, ordered from oldest to newest."""
    accounts = {}
    manual = set(profile.order_numbers)
    for c in conversations:
        manual.update(c.order_numbers)
        if (
            c.onec_config != fingerprint
            or not c.onec_checked_at
            or len(c.onec_clients) != 1
            or c.onec_phone != lookup_phone(c)
        ):
            continue
        account = c.onec_clients[0]
        key = account.get("counterparty_id") or (lookup_phone(c), 0)
        accounts[key] = account
    incomplete = False
    for link in links:
        if link.excluded:
            accounts.pop(link.account_id, None)
        elif link.snapshot and link.account_id not in accounts:
            accounts[link.account_id] = link.snapshot
        elif not link.snapshot and link.account_id not in accounts:
            incomplete = True
    return None if incomplete else eligible_total(accounts, manual)


async def refresh_link():
    with SessionLocal() as db:
        values, fingerprint = connection_settings(db)
        if not all(values):
            return False
        link = db.scalar(
            select(CustomerOneCLink)
            .where(
                CustomerOneCLink.config == fingerprint,
                CustomerOneCLink.excluded.is_(False),
                CustomerOneCLink.next_check <= now(),
            )
            .order_by(CustomerOneCLink.next_check)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if not link:
            return False
        key = (link.customer_id, link.config, link.account_id)
        phone = link.lookup_phone
        link.next_check = now() + timedelta(minutes=15)
        db.commit()
    try:
        accounts = await OneCAdapter(*values).customers(phone)
    except OneCError:
        return True
    with SessionLocal() as db:
        link = db.get(CustomerOneCLink, key, with_for_update=True)
        if link and not link.excluded and link.lookup_phone == phone:
            link.snapshot = next(
                (a for a in accounts if a.get("counterparty_id") == link.account_id), None
            )
            recalculate(db, link.customer_id)
            db.commit()
    return True


async def refresh_links_loop():
    while True:
        try:
            active = await refresh_link()
        except Exception as exc:
            log.warning("onec.link_refresh_failed", extra={"error_type": type(exc).__name__})
            active = False
        await asyncio.sleep(2 if active else 30)
