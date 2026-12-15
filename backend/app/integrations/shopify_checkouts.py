"""Read abandoned checkouts from the configured Fuelparts installation."""

from datetime import datetime, timedelta
from decimal import Decimal

import httpx

SHOP = "fuelparts.myshopify.com"
TOKEN_KEY = "shopify.fuelparts_token"
ENDPOINT = f"https://{SHOP}/admin/api/2026-10/checkouts.json"
FIELDS = (
    "id,name,email,phone,customer,shipping_address,billing_address,total_price,currency,"
    "line_items,shipping_lines,created_at,updated_at,completed_at,closed_at"
)


def read_page(token, phase, cursor, since, until):
    params = {"limit": "50"}
    if cursor:
        params["page_info"] = cursor
    else:
        params.update(status=phase, fields=FIELDS, updated_at_max=until.isoformat())
        if since:
            params["updated_at_min"] = (since - timedelta(minutes=10)).isoformat()
    response = httpx.get(
        ENDPOINT, params=params, headers={"X-Shopify-Access-Token": token}, timeout=25
    )
    response.raise_for_status()
    rows = response.json()["checkouts"]
    if not isinstance(rows, list):
        raise ValueError("invalid checkout list")
    following = response.links.get("next")
    # Reuse only the opaque cursor. The credential always goes to our fixed shop.
    next_cursor = httpx.URL(following["url"]).params["page_info"] if following else None
    if next_cursor and next_cursor == cursor:
        raise ValueError("repeated checkout cursor")
    return rows, next_cursor


def timestamp(raw):
    return datetime.fromisoformat(raw.replace("Z", "+00:00")) if raw else None


def shipping_amount(row):
    # An empty list means no quote. A line with price 0 is free delivery.
    lines = row.get("shipping_lines") or []
    if not lines or any(line.get("price") in (None, "") for line in lines):
        return None
    return sum(Decimal(str(line["price"])) for line in lines)


def checkout_values(row):
    customer = row.get("customer") or {}
    shipping = row.get("shipping_address") or {}
    billing = row.get("billing_address") or {}
    default = customer.get("default_address") or {}
    addresses = [shipping, billing, default]
    phone = (row.get("phone") or customer.get("phone") or "").strip()
    address = next((a for a in addresses if a.get("phone") == phone and phone), {})
    if not phone:
        address = next((a for a in addresses if a.get("phone")), {})
        phone = (address.get("phone") or "").strip()
    country = next((a["country_code"] for a in [address, *addresses] if a.get("country_code")), "")
    buyer = " ".join(filter(None, [customer.get("first_name"), customer.get("last_name")])).strip()
    return {
        "shopify_customer_id": str(customer.get("id") or ""),
        "name": str(row.get("name") or row["id"]),
        "buyer": buyer or next((a["name"] for a in addresses if a.get("name")), ""),
        "email": (row.get("email") or customer.get("email") or "").strip().lower(),
        "phone": phone,
        "country": country.upper()[:2],
        # Shopify already includes delivery, discounts and taxes in total_price.
        "total": None if row.get("total_price") in (None, "") else str(row["total_price"]),
        "shipping_amount": shipping_amount(row),
        "currency": row.get("currency") or "",
        "items": [
            {
                "title": item.get("title") or "",
                "sku": item.get("sku") or "",
                "quantity": item["quantity"],
                "price": item.get("price"),
            }
            for item in row["line_items"]
        ],
        "created_at": timestamp(row["created_at"]),
        "updated_at": timestamp(row["updated_at"]),
        "completed_at": timestamp(row.get("completed_at")),
        "closed_at": timestamp(row.get("closed_at")),
    }
