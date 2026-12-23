"""Resolve a payment to a single 1C expense invoice, without amount or email guesses."""

import logging
import re
from collections import defaultdict
from datetime import date, timedelta
from uuid import UUID

import httpx
from sqlalchemy.orm import Session

from app.core.settings import direct_secret
from app.integrations.onec import customer_endpoint
from app.integrations.shopify_checkouts import TOKEN_KEY
from app.integrations.shopify_orders import ShopifyIndex, payment_orders
from app.services.onec_customers import connection_settings

log = logging.getLogger("crm")
GP_NUMBER = re.compile(r"GP-[0-9]{8}-[A-Z0-9]{10}")
Order = tuple[str, str]
Index = dict[tuple[str, str], set[Order]]


def _identity(data: dict) -> Order:
    uid = UUID(data["id"])
    number = data["number"].strip()
    if not uid.int or not number or len(number) > 80:
        raise ValueError("Invalid 1C order")
    return str(uid), number


def _channels(
    client: httpx.Client, base: str, start: date, end: date, projects: set[str]
) -> tuple[Index, bool]:
    """Read the register in pages, never probe 1C separately for each payment."""
    index: Index = defaultdict(set)
    params: dict[str, int | str] = {
        "page_size": 100,
        "date_from": (start - timedelta(days=7)).isoformat(),
        "date_to": (end + timedelta(days=7)).isoformat(),
    }
    seen: set[str] = set()
    total = None
    for page in range(1, 21):
        data = (
            client.get(base + "/orders", params={**params, "page": page}).raise_for_status().json()
        )
        supports_lookup = data.get("paypal_orders") is True
        if not projects:
            return index, supports_lookup
        if total is None:
            total = data["total"]
        if (
            data["total"] != total
            or data["page"] != page
            or data["page_size"] != 100
            or not data.get("filters")
            or not isinstance(data["orders"], list)
            or len(data["orders"]) != min(100, total - len(seen))
        ):
            raise ValueError("Incomplete 1C register")
        for item in data["orders"]:
            order = _identity(item)
            if order[0] in seen:
                raise ValueError("Changed 1C register")
            seen.add(order[0])
            project, channel = item["project"].strip().casefold(), item["channel"].strip()
            if project in projects and channel:
                index[project, channel].add(order)
        if len(seen) == total:
            return index, supports_lookup
    raise ValueError("1C register too large")


def _payments(rows: list[dict]) -> list[dict]:
    # Currency conversions and releases of disputed funds can also be credits.
    return [
        row for row in rows if row["direction"] == "income" and row["event_code"].startswith("T00")
    ]


def _exact(client: httpx.Client, base: str, keys: list[set[tuple[str, str]]]) -> tuple[Index, bool]:
    index: Index = defaultdict(set)
    partial = False
    for offset in range(0, len(keys), 500):
        requested = set().union(*keys[offset : offset + 500])
        if not requested:
            continue
        payload = {
            field: sorted(k for kind, k in requested if kind == name)
            for name, field in (
                ("invoice", "invoices"),
                ("transaction", "transactions"),
                ("shopify", "shopify"),
            )
        }
        response = client.post(base + "/paypal-orders", json=payload)
        data = response.raise_for_status().json()
        if not isinstance(data["matches"], list):
            raise ValueError("Invalid 1C payment lookup")
        partial |= bool(data.get("partial"))
        for item in data["matches"]:
            key = item["kind"], item["key"]
            if key not in requested:
                raise ValueError("Unrequested 1C payment")
            index[key].add(_identity(item))
    return index, partial


def _match(
    client: httpx.Client,
    base: str,
    start: date,
    end: date,
    payments: list[dict],
    shopify: ShopifyIndex | None = None,
) -> None:
    keys: list[set[tuple[str, str]]] = []
    channels: list[tuple[str, str] | None] = []
    for row in payments:
        ids = set()
        if re.fullmatch(r"[a-zA-Z0-9_-]{10,24}", row["transaction_id"]):
            ids.add(("transaction", row["transaction_id"]))
        invoice = row.get("_paypal_invoice", "")
        if re.fullmatch(r"INV2-[A-Z0-9-]{10,95}", invoice):
            ids.add(("invoice", invoice))
        channel = row["invoice_id"]
        candidates = (shopify or {}).get((channel, row["transaction_id"]), set())
        if len(candidates) > 1:
            # Even a single 1C result could be the wrong one for a shared reference.
            ids.clear()
            channels.append(None)
        elif candidates:
            uid, name = next(iter(candidates))
            ids.add(("shopify", uid))
            channels.append(("crdi", name) if re.fullmatch(r"#[0-9]+", name) else None)
        else:
            channels.append(("korean.parts", channel) if GP_NUMBER.fullmatch(channel) else None)
        keys.append(ids)
    if not any(channels) and not any(keys):
        return
    projects = {k[0] for k in channels if k}
    register, supports_lookup = _channels(client, base, start, end, projects)
    direct: Index = {}
    partial = False
    # Only send payment identifiers to 1C if its orders service advertises
    # the read-only batch lookup. Older extensions support channel matching.
    if supports_lookup:
        try:
            direct, partial = _exact(client, base, keys)
        except httpx.HTTPError:
            partial = True
    for row, ids, channel_key in zip(payments, keys, channels, strict=True):
        if partial and ids:
            row["orders_unavailable"] = True
            continue
        matches = {order for key in ids for order in direct.get(key, ())}
        if channel_key:
            matches.update(register.get(channel_key, ()))
        if len(matches) == 1:
            row["order_id"], row["order_number"] = next(iter(matches))


def _shopify(db: Session, payments: list[dict], start: date, end: date) -> ShopifyIndex:
    requested = {
        (row["invoice_id"], row["transaction_id"])
        for row in payments
        if re.fullmatch(r"[a-zA-Z0-9]{25}", row["invoice_id"])
    }
    if not requested:
        return {}
    try:
        token = direct_secret(db, TOKEN_KEY)
        db.commit()
        if not token:
            return {}
        with httpx.Client(timeout=httpx.Timeout(10, connect=3), trust_env=False) as client:
            return payment_orders(client, token, start, end, requested)
    except Exception as exc:
        db.rollback()
        log.warning("paypal.shopify.unavailable", extra={"error_type": type(exc).__name__})
        for row in payments:
            if (row["invoice_id"], row["transaction_id"]) in requested:
                row["orders_unavailable"] = True
        return {}


def attach_orders(db: Session, rows: list[dict], start: date, end: date) -> None:
    payments = _payments(rows)
    if not payments:
        return
    try:
        (url, username, password), _ = connection_settings(db)
        db.commit()
        if not all((url, username, password)):
            return
        base = customer_endpoint(url).rsplit("/", 1)[0]
        shopify = _shopify(db, payments, start, end)
        with httpx.Client(
            auth=(username, password),
            timeout=httpx.Timeout(8, connect=3),
            follow_redirects=False,
            trust_env=False,
        ) as client:
            _match(client, base, start, end, payments, shopify)
    except Exception as exc:
        # Keep the financial journal available during 1C outages. Never log payment data.
        db.rollback()
        log.warning("paypal.orders.unavailable", extra={"error_type": type(exc).__name__})
        for row in payments:
            row["orders_unavailable"] = True
