"""Synthetic invoices, no live rate requests or bookings."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException

from app.ems import api as ems
from app.ems import invoices, valuation
from app.ems.invoices import request as read_invoice
from app.ems.parcel import fields
from app.fedex import api as fedex
from app.fedex.shipment import Issue, shipment


@pytest.mark.parametrize(("raw", "iso"), [
    ("643", "RUB"), ("руб.", "RUB"), ("840", "USD"), (" usd ", "USD"),
    ("410", "KRW"), ("978", "EUR"), ("036", "AUD"), ("392", "JPY"), ("", ""),
])
def test_currency_codes(raw, iso):
    assert valuation.code(raw) == iso


def test_rates_freshness_and_cache(monkeypatch):
    today = datetime.now(UTC).date()
    rows = [
        dict(base="USD", quote="RUB", rate=80.5, date=today.isoformat()),
        dict(base="USD", quote="EUR", rate=1, date=(today - timedelta(days=8)).isoformat()),
        dict(base="USD", quote="KRW", rate=-3, date=today.isoformat()),
        dict(base="EUR", quote="RUB", rate=11, date=today.isoformat()),
    ]
    feed = Mock(return_value=httpx.Response(200, json=rows,
                                           request=httpx.Request("GET", "https://example.invalid")))
    monkeypatch.setattr(valuation.httpx, "get", feed)
    monkeypatch.setattr(valuation, "_refresh", 0)
    monkeypatch.setattr(valuation, "_rates", {})
    assert valuation.rate("RUB") == (today, Decimal("80.5"))
    assert valuation.rate("EUR") is None
    assert valuation.rate("KRW") is None
    feed.assert_called_once_with("https://api.frankfurter.dev/v2/rates?base=USD",
                                 timeout=4, trust_env=False)
    monkeypatch.setattr(valuation, "_refresh", 0)
    feed.side_effect = httpx.ReadTimeout("offline")
    assert valuation.rate("RUB") == (today, Decimal("80.5"))
    assert valuation.rate("GBP") is None


@pytest.fixture
def invoice(monkeypatch):
    sender, p = ems.example()
    inv = invoices.Invoice(
        id=uuid4(), number="INV-1", shipping="80", amount="380.40", channel="", date="2026-01-10", carrier="", tracking="",
        closed=False, returns=False, currency="643", country=p.country, weight_kg="0.99",
        length=p.length, width=p.width, height=p.height, recipient=p.recipient,
        items=[dict(part=r.part, kind="", kind_name="MOBS", description=r.description,
                    qty=r.qty, amount=amount, weight_kg=Decimal(r.grams)/1000/r.qty,
                    hs="", origin=r.origin) for r, amount in zip(p.items, ["100.40", "200.00"])],
    )
    monkeypatch.setattr(invoices, "request", lambda db, ident: inv)
    monkeypatch.setattr(invoices, "catalog_rows", lambda rows: {
        r.part: [{"hs_code": r.hs, "nomenclature_type": "MOBS"}] for r in p.items
    })
    exporter = sender.model_dump() | {"registration": "TEST-123"}
    monkeypatch.setattr(fedex, "direct_secret", lambda db, key: exporter)
    for module in (ems, fedex):
        monkeypatch.setattr(module, "settings", lambda db: SimpleNamespace(sender=sender))
    monkeypatch.setattr(valuation, "rate", lambda currency: (datetime.now(UTC).date(), Decimal(80)))
    return inv


@pytest.mark.parametrize(("mode", "expected"), [
    ("convert", [126, 250]), ("already_usd", [10040, 20000]),
])
def test_shared_values_and_documents(invoice, mode, expected):
    info, original = fedex.source(None, invoice.id)
    data = ems.order(None, invoice.id)
    assert info["valuation"] == data["valuation"]
    assert original.total == 0
    assert info["valuation"]["currency"] == "RUB"
    p = valuation.selected(original, info["valuation"], mode)
    assert [r.cents for r in p.items] == expected
    assert p.total == sum(expected)
    assert fields(p, data["sender"], "TEST")["value"] == ";".join(
        f"{v/100:.2f}" for v in expected
    )
    options = Issue(revision=info["revision"], parcel=info["parcel"], confirm=True,
                    amount_mode=mode, service="INTERNATIONAL_ECONOMY", duties="DDP", invoice="ETD")
    req = shipment(p, info["sender"], options, "TEST", info["invoice_number"],
                   info["invoice_date"], info["product_ids"])
    customs = req["customsClearanceDetail"]
    assert customs["totalCustomsValue"] == dict(currency="USD", amount=sum(expected)/100)
    assert [c["customsValue"]["amount"] for c in customs["commodities"]] == [v/100 for v in expected]
    assert invoice.items[0].amount == Decimal("100.40")
    assert original.total == 0


def test_missing_rate_never_relabels_amounts(invoice, monkeypatch):
    monkeypatch.setattr(valuation, "rate", lambda currency: None)
    for code in ("643", "unknown", ""):
        invoice.currency = code
        info, p = fedex.source(None, invoice.id)
        assert not info["valuation"].get("convert")
        for mode in (None, "convert"):
            with pytest.raises(HTTPException) as exc:
                valuation.selected(p, info["valuation"], mode)
            assert exc.value.status_code == 422
        assert valuation.selected(p, info["valuation"], "already_usd").total == 30040


def test_changed_rate_and_modified_amount_block_before_booking(invoice, monkeypatch):
    info, _ = fedex.source(None, invoice.id)
    body = Issue(revision=info["revision"], parcel=info["parcel"], confirm=True,
                 service="INTERNATIONAL_ECONOMY", duties="DDP", invoice="ETD")
    with pytest.raises(HTTPException) as exc:
        fedex.issue(invoice.id, body, None)
    assert exc.value.status_code == 422
    body.amount_mode = "convert"
    with pytest.raises(HTTPException) as exc:
        fedex.issue(invoice.id, body, None)
    assert exc.value.status_code == 409 and "суммы" in exc.value.detail
    monkeypatch.setattr(valuation, "rate", lambda currency: (datetime.now(UTC).date(), Decimal(81)))
    with pytest.raises(HTTPException) as exc:
        fedex.issue(invoice.id, body, None)
    assert exc.value.status_code == 409 and "Обновите форму" in exc.value.detail


def test_usd_needs_neither_rate_nor_selection(invoice, monkeypatch):
    invoice.currency = "840"
    monkeypatch.setattr(valuation, "rate", lambda currency: pytest.fail("unexpected exchange"))
    data = ems.order(None, invoice.id)
    assert "valuation" not in data and data["parcel"].total == 30040
    with pytest.raises(HTTPException):
        valuation.selected(data["parcel"], None, "convert")


@pytest.mark.parametrize("mode,shipping,total", [("convert", 100, 476), ("already_usd", 8000, 38040)])
def test_shipping_uses_selected_currency(invoice, mode, shipping, total):
    info, p = fedex.source(None, invoice.id)
    assert info["invoice_totals"] == ems.order(None, invoice.id)["invoice_totals"]
    p = valuation.selected(p, info["valuation"], mode)
    assert valuation.checked_shipping(info, mode, p) == shipping
    assert p.total + shipping == total


@pytest.mark.parametrize("fee,amount", [(None, "300.40"), ("-1", "299.40"), ("80", None),
                                         ("80.00", "380.39"), ("0.40", "300.80")])
def test_shipping_rejects_missing_negative_mismatched_and_rounded_totals(invoice, fee, amount):
    invoice.shipping = Decimal(fee) if fee else None
    invoice.amount = Decimal(amount) if amount else None
    info, original = fedex.source(None, invoice.id)
    p = valuation.selected(original, info["valuation"], "convert")
    with pytest.raises(HTTPException) as exc:
        valuation.checked_shipping(info, "convert", p)
    assert exc.value.status_code == 422


def test_order_detail_has_amount_and_shipping_but_no_extra_customer_fields(invoice, monkeypatch):
    raw = invoice.model_dump(mode="json")
    raw.update(date="2026-01-10T12:15:00", shipping=80, amount=380.4, client_comment="ignored")
    raw["items"][0].update(price=10, received_qty=1)
    original_client = httpx.Client

    def reply(request):
        assert request.url.path.endswith("/orders") and request.url.params["id"] == str(invoice.id)
        return httpx.Response(200, json=raw)

    monkeypatch.setattr(invoices, "connection_settings", lambda db: (("https://example.test", "u", "p"), None))
    monkeypatch.setattr(httpx, "Client", lambda **kw: original_client(transport=httpx.MockTransport(reply), **kw))
    inv = read_invoice(Mock(), ident=invoice.id)
    assert inv.shipping == 80 and inv.amount == Decimal("380.4") and inv.date == "2026-01-10"
    assert "client_comment" not in inv.model_dump() and "price" not in inv.items[0].model_dump()
