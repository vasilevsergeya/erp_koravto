"""Only exact, unambiguous 1C orders can become links in the PayPal register."""

from datetime import date
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest

from app.services import paypal_orders as links

START = date(2026, 12, 1)
END = date(2026, 12, 22)
GP = "GP-20261217-1EF0ABC2D3"
ROOT = "https://one.example.test/hs/koravto"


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


def resolve(payments, orders, **extra):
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
        links._match(client, ROOT, START, END, links._payments(payments))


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
        import json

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
