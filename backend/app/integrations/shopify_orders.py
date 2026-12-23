"""Read Shopify payment references for a PayPal report. No customer fields or writes."""

import re
from collections import defaultdict
from datetime import date, timedelta

import httpx

from app.integrations.shopify_checkouts import SHOP

Payment = tuple[str, str]  # PayPal invoice_id and transaction_id
ShopifyIndex = dict[Payment, set[tuple[str, str]]]  # Shopify legacy ID and order name

_ORDERS = """
query PaymentOrders($query: String!, $cursor: String) {
  orders(first: 100, sortKey: CREATED_AT, query: $query, after: $cursor) {
    nodes {
      legacyResourceId name
      transactions { gateway kind status paymentId authorizationCode }
    }
    pageInfo { hasNextPage endCursor }
  }
}
"""


def payment_orders(
    client: httpx.Client, token: str, start: date, end: date, requested: set[Payment]
) -> ShopifyIndex:
    """Compare locally, keeping each pair on the same successful PayPal transaction."""
    index: ShopifyIndex = defaultdict(set)
    if not requested or not token:
        return index
    # Allow for authorizations before capture and the Korean day boundary.
    variables = {
        "query": f"created_at:>={start - timedelta(days=7)} created_at:<{end + timedelta(days=2)}"
    }
    cursors: set[str] = set()
    for _ in range(20):
        response = client.post(
            f"https://{SHOP}/admin/api/2026-10/graphql.json",
            headers={"X-Shopify-Access-Token": token},
            json={"query": _ORDERS, "variables": variables},
            follow_redirects=False,
        )
        data = response.raise_for_status().json()
        if data.get("errors"):
            raise ValueError("Incomplete Shopify response")
        orders = data["data"]["orders"]
        for order in orders["nodes"]:
            for tx in order["transactions"]:
                if (
                    tx["gateway"] != "paypal"
                    or tx["kind"] not in ("SALE", "CAPTURE")
                    or tx["status"] != "SUCCESS"
                ):
                    continue
                key = tx["paymentId"], tx["authorizationCode"]
                if key in requested:
                    uid = str(order["legacyResourceId"])
                    if not re.fullmatch(r"[1-9][0-9]{0,19}", uid):
                        raise ValueError("Invalid Shopify order ID")
                    index[key].add((uid, order["name"]))
        page = orders["pageInfo"]
        if page["hasNextPage"] is False:
            return index
        cursor = page["endCursor"]
        if not cursor or cursor in cursors:
            raise ValueError("Invalid Shopify cursor")
        cursors.add(cursor)
        variables["cursor"] = cursor
    raise ValueError("Shopify order register too large")
