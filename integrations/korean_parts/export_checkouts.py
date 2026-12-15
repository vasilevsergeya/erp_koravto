"""Publish the global korean.parts storefront's checkout journal to its ERP."""

import json
import os
import sqlite3
import time
from decimal import Decimal
from http.client import HTTPSConnection
from pathlib import Path

DATABASE = "/home/ubuntu/gparts-python/data/parts.sqlite3"
ERP_HOST = "erp.korean.parts"
ENDPOINT = "/api/webhooks/korean-parts/checkouts"
ABANDONED_SECONDS = 1800


def quoted_shipping(db, row, items, currency):
    shipping = json.loads(row["shipping_json"] or "null") or {}
    amount = shipping.get("amount")
    if amount in (None, "") or shipping.get("currency") != currency or not items:
        return None
    # The storefront can retain both the old quote ID and shipping_json after
    # an edit. Verify the items at the successful quote, not just the ID.
    event = db.execute(
        """
        SELECT e.items_json FROM audit_shipping_quotes q
        JOIN audit_cart_events e ON e.cart_id=q.cart_id AND e.action='shipping_success'
            AND e.created_at BETWEEN q.created_at AND q.created_at+1
        WHERE q.cart_id=? AND q.quote_id=? AND q.snapshot_json=?
        ORDER BY q.created_at DESC, e.created_at, e.id LIMIT 1
        """,
        (row["id"], row["quote_id"], row["shipping_json"]),
    ).fetchone()

    def signature(lines):
        return sorted(
            (str(i.get("product_id")), i.get("part_number") or "", int(i.get("quantity") or 1))
            for i in lines
        )

    if not event or signature(json.loads(event[0])) != signature(items):
        return None
    return str(amount)


def export_row(db, row, cutoff):
    customer = json.loads(row["customer_json"])
    raw_items = json.loads(row["items_json"])
    items = [
        {
            "sku": item.get("part_number") or "",
            "title": item.get("title") or "",
            "quantity": int(item.get("quantity") or 1),
            "price": item.get("price"),
        }
        for item in raw_items
    ]
    currency = row["currency"] or row["store_currency"]
    total = row["total"] or None
    # audit_carts.total can still refer to the cart before an add/remove.
    if items and all(i["price"] not in (None, "") for i in items):
        total = str(sum(Decimal(str(i["price"])) * i["quantity"] for i in items))
    if row["order_id"]:
        state = "completed"
    elif not items:
        state = "empty"
    elif row["updated_at"] <= cutoff - ABANDONED_SECONDS:
        state = "abandoned"
    else:
        state = "active"
    # A completed checkout enters the historical list only if its cart had already
    # spent 30 minutes idle with items before conversion, or ERP had seen it abandoned.
    historic = False
    if state == "completed":
        historic = bool(
            db.execute(
                """
            SELECT 1 FROM (
                SELECT items_json, action, created_at,
                       lead(created_at) over (ORDER BY created_at,id) AS next_at
                FROM audit_cart_events WHERE cart_id=?
                  AND id <= coalesce((SELECT min(id) FROM audit_cart_events
                      WHERE cart_id=? AND action='order_success'), 9223372036854775807)
            ) WHERE action != 'order_success' AND items_json != '[]' AND next_at-created_at>=?
            LIMIT 1
        """,
                (row["id"], row["id"], ABANDONED_SECONDS),
            ).fetchone()
        )
    return {
        "id": row["id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "state": state,
        "historically_abandoned": historic,
        "buyer": customer.get("full_name") or "",
        "email": customer.get("email") or "",
        "phone": customer.get("phone") or "",
        "country": customer.get("phone_country")
        or (customer.get("shipping_address") or {}).get("country_code")
        or "",
        "items": items,
        "total": total,
        "shipping_amount": quoted_shipping(db, row, raw_items, currency),
        "currency": currency,
    }


def run():
    token = (
        (Path(os.environ["CREDENTIALS_DIRECTORY"]) / "erp-token").read_text().strip()
    )
    cutoff = int(time.time())

    def send(rows, finished=False):
        body = json.dumps(
            {"observed_at": cutoff, "rows": rows, "finished": finished}
        ).encode()
        if len(body) > 700000 and len(rows) > 1:
            middle = len(rows) // 2
            send(rows[:middle])
            return send(rows[middle:], finished)
        connection = HTTPSConnection(ERP_HOST, timeout=45)
        try:
            connection.request(
                "POST",
                ENDPOINT,
                body=body,
                headers={
                    "Authorization": "Bearer " + token,
                    "Content-Type": "application/json",
                },
            )
            response = connection.getresponse()
            if response.status != 200:
                raise RuntimeError(
                    f"ERP checkout import returned HTTP {response.status}"
                )
            return json.load(response)
        finally:
            connection.close()

    since = send([])["synced_through"]
    lower = max(0, (since or 0) - ABANDONED_SECONDS - 60)
    with sqlite3.connect(f"file:{DATABASE}?mode=ro", uri=True, timeout=10) as db:
        db.row_factory = sqlite3.Row
        # Include conversions recorded by the payment callback after the cart's last edit.
        result = db.execute(
            """
            SELECT c.id,c.created_at,c.updated_at,c.customer_json,c.items_json,c.total,c.currency,
                   c.order_id,c.quote_id,c.shipping_json,p.currency AS store_currency
            FROM audit_carts c JOIN partners p ON p.id=c.partner_id
            WHERE p.is_global=1 AND c.updated_at<=? AND (c.updated_at>=? OR c.id IN
                (SELECT cart_id FROM audit_cart_events WHERE action='order_success'
                 AND created_at BETWEEN ? AND ?))
            ORDER BY c.id
        """,
            (cutoff, lower, lower, cutoff),
        )
        count = 0
        while batch := result.fetchmany(30):
            send([export_row(db, row, cutoff) for row in batch])
            count += len(batch)
    send([], True)
    print(f"Checkout journal synchronized, {count} source records checked")


if __name__ == "__main__":
    run()
