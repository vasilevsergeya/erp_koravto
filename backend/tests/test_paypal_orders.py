"""Only exact, unambiguous 1C orders can become links in the PayPal register."""

import json
from datetime import date
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest

from app.integrations.shopify_checkouts import SHOP
from app.integrations.shopify_orders import payment_orders
from app.services import paypal_orders as links

START = date(2026, 12, 1)
END = date(2026, 12, 22)
GP = "GP-20261217-1EF0ABC2D3"
ROOT = "https://one.example.test/hs/koravto"
PAYMENT_ID = "A" * 25
TX = "B" * 17
SHOPIFY = {(PAYMENT_ID, TX): {("1234567890123", "#1234")}}


def payment(invoice=GP, **fields):
    return {
        "transaction_id": "TX1",
        "event_code": "T0006",
        "direction": "income",
        "invoice_id": invoice,
        "reference_id": "",
        "gross": "85.40",
        **fields,
    }


def order(**fields):
    return {
        "id": str(uuid4()),
        "project": "Korean.Parts",
        "channel": GP,
        "number": "00НФ-001234",
        **fields,
    }


def resolve(payments, orders, shopify=None, **extra):
    def handle(request):
        assert request.url.path.endswith("/orders")
        return httpx.Response(
            200,
            json=dict(
                page=1, page_size=100, total=len(orders), orders=orders, filters={"projects": []}
            )
            | extra,
        )

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        links._match(client, ROOT, START, END, links._payments(payments), shopify)


def test_exact_channel_and_project_only():
    rows = [payment(), payment("1234", transaction_id="TX2"), payment("01", transaction_id="TX3")]
    doc = order()
    resolve(rows, [doc, order(project="another"), order(channel=GP + "0"), order(channel="1234")])
    assert (rows[0]["order_id"], rows[0]["order_number"]) == (doc["id"], doc["number"])
    assert all("order_id" not in row for row in rows[1:])


def test_no_guessing_or_links_on_nonpayments():
    rows = [
        payment(),
        payment(direction="expense"),
        payment(event_code="T1111"),
        payment(event_code="T0200"),
    ]
    resolve(rows, [order(), order()])
    assert not any("order_number" in r for r in rows)
    resolve(rows, [order()])
    assert all("order_number" not in r for r in rows[1:])


def test_reject_incomplete_lookup_and_bad_uuid():
    rows = [payment()]
    with pytest.raises(ValueError):
        resolve(rows, [order()], total=2)
    with pytest.raises(ValueError):
        resolve(rows, [order(id="bad")])
    assert "order_id" not in rows[0]


def test_1c_outage_does_not_break_financial_rows(monkeypatch):
    monkeypatch.setattr(
        links, "connection_settings", lambda db: (("https://one.example.test", "test", "test"), "")
    )
    monkeypatch.setattr(links, "_match", Mock(side_effect=httpx.ConnectTimeout("private")))
    rows = [payment()]
    links.attach_orders(Mock(), rows, START, END)
    assert rows == [payment(orders_unavailable=True)]


def test_direct_invoice_and_transaction_must_agree():
    invoice = "INV2-AAAA-BBBB-CCCC-DDDD"
    tx = "ABCD1234567"
    doc = order()
    rows = [payment("1234", transaction_id=tx, _paypal_invoice=invoice)]
    matches = [
        {**doc, "kind": "transaction", "key": tx},
        {**doc, "kind": "invoice", "key": invoice},
    ]

    def handle(request):
        if request.method == "GET":
            return httpx.Response(200, json={"paypal_orders": True})
        assert request.method == "POST" and request.url.path.endswith("/paypal-orders")
        assert json.loads(request.content) == dict(
            transactions=[tx], invoices=[invoice], shopify=[]
        )
        return httpx.Response(200, json={"matches": matches})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        links._match(client, ROOT, START, END, rows)
        assert rows[0]["order_id"] == doc["id"]
        matches[1]["id"] = str(uuid4())
        rows = [payment("1234", transaction_id=tx, _paypal_invoice=invoice)]
        links._match(client, ROOT, START, END, rows)
        assert "order_number" not in rows[0]


def test_old_extension_uses_channel_when_payment_lookup_absent():
    doc = order()
    rows = [payment(transaction_id="ABCD1234567")]

    def handle(request):
        assert request.method == "GET"
        return httpx.Response(
            200, json=dict(total=1, page=1, page_size=100, filters={"projects": []}, orders=[doc])
        )

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        links._match(client, ROOT, START, END, rows)
    assert rows[0]["order_number"] == doc["number"]


def shopify_page(nodes, cursor=None):
    page = {"hasNextPage": bool(cursor), "endCursor": cursor}
    return {"data": {"orders": {"nodes": nodes, "pageInfo": page}}}


@pytest.mark.parametrize("kind", ["SALE", "CAPTURE"])
def test_shopify_uses_both_identifiers_and_only_successful_paypal_charges(kind):
    sale = dict(
        gateway="paypal", kind=kind, status="SUCCESS", paymentId=PAYMENT_ID, authorizationCode=TX
    )
    ignored = [
        sale | {"kind": "REFUND"},
        sale | {"gateway": "other"},
        sale | {"status": "FAILURE"},
        sale | {"paymentId": "C" * 25},
        sale | {"authorizationCode": "D" * 17},
    ]
    pages = [
        shopify_page(
            [dict(legacyResourceId="1234567890124", name="#1235", transactions=ignored)], "next"
        ),
        shopify_page([dict(legacyResourceId="1234567890123", name="#1234", transactions=[sale])]),
    ]

    def handle(request):
        assert request.url.host == SHOP and request.headers["X-Shopify-Access-Token"] == "test"
        assert "authorization" not in request.headers
        assert PAYMENT_ID.encode() not in request.content and TX.encode() not in request.content
        assert json.loads(request.content)["variables"].get("cursor") == (
            None if len(pages) == 2 else "next"
        )
        return httpx.Response(200, json=pages.pop(0))

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        assert payment_orders(client, "", START, END, set(SHOPIFY)) == {}
        assert payment_orders(client, "test", START, END, set()) == {}
        assert payment_orders(client, "test", START, END, set(SHOPIFY)) == SHOPIFY
        assert not pages


@pytest.mark.parametrize(
    "page", [shopify_page([], "repeated"), {**shopify_page([]), "errors": [{"message": "error"}]}]
)
def test_incomplete_shopify_scan_is_rejected(page):
    with httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=page))
    ) as client:
        with pytest.raises(ValueError):
            payment_orders(client, "test", START, END, set(SHOPIFY))


def test_shopify_legacy_channel_requires_unique_shopify_order_and_crdi_project():
    doc = order(project="CRDI", channel="#1234")
    docs = [doc, order(channel="#1234"), order(project="CRDI", channel="#12345")]
    row = payment(PAYMENT_ID, transaction_id=TX)
    rows = [row.copy(), payment(PAYMENT_ID, transaction_id="D" * 17)]
    resolve(rows, docs, SHOPIFY)
    assert rows[0]["order_id"] == doc["id"]
    assert "order_id" not in rows[1]
    resolve(
        [row], docs, {(PAYMENT_ID, TX): {("1234567890123", "#1234"), ("1234567890124", "#1235")}}
    )
    assert "order_id" not in row


@pytest.mark.parametrize("outcome", ["exact", "conflict", "partial", 404, 405, 500])
def test_shopify_1c_batch_must_be_complete_and_consistent(outcome):
    doc = order(project="CRDI", channel="#1234")
    rows = [payment(PAYMENT_ID, transaction_id=TX)]
    calls = []

    def handle(request):
        assert "X-Shopify-Access-Token" not in request.headers
        if request.method == "GET":
            docs = [] if outcome == "exact" else [doc]
            return httpx.Response(
                200,
                json=dict(
                    page=1,
                    page_size=100,
                    total=len(docs),
                    orders=docs,
                    filters={"projects": []},
                    paypal_orders=True,
                ),
            )
        assert request.url.path.endswith("/paypal-orders")
        calls.append(json.loads(request.content))
        if isinstance(outcome, int):
            return httpx.Response(outcome)
        match = {**doc, "kind": "shopify", "key": "1234567890123"}
        if outcome == "conflict":
            match["id"] = str(uuid4())
        return httpx.Response(200, json={"matches": [match], "partial": outcome == "partial"})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        links._match(client, ROOT, START, END, rows, SHOPIFY)
    assert calls == [dict(transactions=[TX], invoices=[], shopify=["1234567890123"])]
    if outcome == "exact":
        assert rows[0]["order_id"] == doc["id"]
    else:
        assert "order_id" not in rows[0]
        if outcome != "conflict":
            assert rows[0]["orders_unavailable"]


@pytest.mark.parametrize("token", ["", "test"])
def test_missing_or_unavailable_shopify_preserves_korean_parts_links(monkeypatch, token):
    rows = [payment(), payment(PAYMENT_ID, transaction_id=TX)]
    doc = order()
    lookup = Mock(side_effect=httpx.ConnectTimeout("unavailable"))
    monkeypatch.setattr(links, "direct_secret", lambda db, key: token)
    monkeypatch.setattr(links, "payment_orders", lookup)
    index = links._shopify(Mock(), rows, START, END)
    assert index == {}
    if token:
        lookup.assert_called_once()
        assert lookup.call_args.args[-1] == set(SHOPIFY)
        assert rows[1]["orders_unavailable"]
    else:
        lookup.assert_not_called()
    resolve(rows, [doc], index)
    assert rows[0]["order_id"] == doc["id"]
    assert "orders_unavailable" not in rows[0]
    assert "order_id" not in rows[1]
