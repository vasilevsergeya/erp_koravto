from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import onec_orders as orders
from app.api.auth import current_user
from app.core.db import get_db

url = "/api/onec-orders"


def row():
    return dict(
        id=str(uuid4()),
        number="INV-1",
        channel="123",
        date="2026-02-01T10:11:12",
        client="Example",
        client_code="TEST",
        project="Online",
        amount="103.41",
        currency="978",
        currency_name="EUR",
        country="DE",
        country_name="Germany",
        status="",
    )


def detail():
    return dict(
        **row(),
        posted=True,
        closed=True,
        returns=False,
        carrier="Post",
        tracking="track",
        weight_kg=None,
        length=0,
        width=0,
        height=0,
        company="",
        payment="",
        recipient=dict(
            name="Example", street="", city="", region="", postal="", email="", phone=""
        ),
        items=[
            dict(
                part="A",
                kind="",
                kind_name="",
                description="Filter",
                qty="1.5",
                price="2.00",
                amount="3.00",
                weight_kg=None,
                hs="",
                origin="KR",
            )
        ]
        * 101,
        shipping="0.41",
        discount=0,
        extra=0,
        refunded=0,
        comment="",
        client_comment="",
    )


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(orders.router)
    db = Mock()
    db.execute.return_value = []
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[current_user] = lambda: SimpleNamespace(role="manager")
    with TestClient(app) as c:
        yield c


def test_access(client):
    with patch.object(orders, "fetch") as fetch:
        client.app.dependency_overrides[current_user] = lambda: SimpleNamespace(role="staff")
        assert client.get(url).status_code == 403
        assert client.get(f"{url}/{uuid4()}").status_code == 403
        del client.app.dependency_overrides[current_user]
        assert client.get(url).status_code == 401
        fetch.assert_not_called()


def test_paging_and_exact_amounts(client):
    a, b = row(), row()
    with patch.object(
        orders,
        "fetch",
        return_value=dict(
            page=2,
            page_size=2,
            total=4,
            orders=[a, b],
        ),
    ) as fetch:
        data = client.get(url, params={"page": 2, "page_size": 2, "q": "  123  "}).json()
        assert fetch.call_args.args[1] == {"page": 2, "page_size": 2, "q": "123", "contacts": 1}
        assert data["total"] == 4 and [x["id"] for x in data["orders"]] == [a["id"], b["id"]]
        assert data["orders"][0]["amount"] == "103.41"
        assert client.get(url).status_code == 502
        fetch.return_value = dict(page=1, page_size=25, total=2, orders=[a, a])
        assert client.get(url).status_code == 502
        fetch.return_value = dict(page=1, page_size=25, total=0, orders=[])
        assert client.get(url).json()["total"] == 0


@pytest.mark.parametrize("query", ["page=0", "page_size=0", "page_size=101", "q=" + "a" * 101])
def test_bad_page(client, query):
    with patch.object(orders, "fetch") as fetch:
        assert client.get(url + "?" + query).status_code == 422
        fetch.assert_not_called()


def test_detail_independent_of_ems_restrictions(client):
    client.app.dependency_overrides[current_user] = lambda: SimpleNamespace(role="admin")
    record = detail()
    with patch.object(orders, "fetch", return_value=record) as fetch:
        data = client.get(url + "/" + record["id"]).json()
        assert fetch.call_args.args[1] == {"id": record["id"]}
        assert len(data["items"]) == 101 and data["items"][0]["qty"] == "1.5"
        assert data["currency_name"] == "EUR" and data["shipping"] == "0.41"
        assert data["packaging_type"] == "YOUR_PACKAGING"
        codes = {entry["code"] for entry in data["packaging_types"]}
        assert {"YOUR_PACKAGING", "FEDEX_PAK", "FEDEX_TUBE"} <= codes
        assert "UNSUPPORTED" not in codes
        assert client.get(f"{url}/{uuid4()}").status_code == 502


@pytest.mark.parametrize(
    ("status", "code", "expected"),
    [
        (404, "invoice_not_found", 404),
        (404, "unknown_method", 503),
        (403, "forbidden", 403),
        (500, "internal_error", 502),
        (200, "bad_data", 502),
    ],
)
def test_upstream_errors_are_safe(client, status, code, expected, monkeypatch):
    def reply(request):
        assert request.method == "GET" and request.url.path == "/base/hs/koravto/orders"
        return httpx.Response(status, json={"error": code, "test": "private-value"})

    cls = httpx.Client
    monkeypatch.setattr(
        orders, "connection_settings", lambda db: (("https://example.test/base", "u", "p"), None)
    )
    monkeypatch.setattr(
        orders.httpx, "Client", lambda **kw: cls(transport=httpx.MockTransport(reply), **kw)
    )
    response = client.get(f"{url}/{uuid4()}")
    assert response.status_code == expected
    assert "private-value" not in response.text


def test_literal_spaces_and_plus_in_customer_search(client, monkeypatch):
    def reply(request):
        assert request.url.query == b"page=1&page_size=25&q=Example%20Buyer%20%2B%20Co&contacts=1"
        return httpx.Response(200, json=dict(page=1, page_size=25, total=0, orders=[]))

    cls = httpx.Client
    monkeypatch.setattr(
        orders, "connection_settings", lambda db: (("https://example.test/base", "u", "p"), None)
    )
    monkeypatch.setattr(
        orders.httpx, "Client", lambda **kw: cls(transport=httpx.MockTransport(reply), **kw)
    )
    assert client.get(url, params={"q": "Example Buyer + Co"}).status_code == 200


def test_combined_filters_preserve_unassigned_status_and_inclusive_dates(client):
    record = dict(row(), date="2026-02-01T23:59:59")
    filters = dict(projects=["Online", ""], countries=["Germany"], statuses=["", "Готов"])
    page = dict(page=2, page_size=1, total=2, orders=[record], filters=filters)
    params = dict(
        page=2,
        page_size=1,
        q="Example",
        project="Online",
        country="Germany",
        status="",
        date_from="2026-02-01",
        date_to="2026-02-01",
        sort="amount",
        direction="asc",
    )
    with patch.object(orders, "fetch", return_value=page) as fetch:
        response = client.get(url, params=params)
        assert response.status_code == 200 and fetch.call_args.args[1] == (params | {'contacts': 1})
        assert response.json()["filters"] == filters
        assert response.json()["total"] == 2
        for wrong in [
            dict(status="Готов"),
            dict(project="Other"),
            dict(country="France"),
            dict(date_from="2026-02-02", date_to=None),
            dict(date_to="2026-01-31", date_from=None),
        ]:
            query = {k: v for k, v in (params | wrong).items() if v is not None}
            assert client.get(url, params=query).status_code == 502


@pytest.mark.parametrize(
    "sort",
    ["order", "number", "date", "client", "client_code", "amount", "project", "country", "status"],
)
@pytest.mark.parametrize("direction", ["asc", "desc"])
def test_sort_keys(client, sort, direction):
    data = dict(
        page=1,
        page_size=25,
        total=0,
        orders=[],
        filters=dict(projects=[], countries=[], statuses=[]),
    )
    with patch.object(orders, "fetch", return_value=data) as fetch:
        assert client.get(url, params=dict(sort=sort, direction=direction)).status_code == 200
        args = fetch.call_args.args[1]
        assert (args.get("sort", "date"), args.get("direction", "desc")) == (sort, direction)


@pytest.mark.parametrize(
    "params",
    [
        {"date_from": "2026-02-03", "date_to": "2026-02-02"},
        {"date_to": "2026-02-30"},
        {"sort": "id"},
        {"direction": "up"},
        {"project": "a" * 251},
        {"country": "x" * 251},
        {"status": "x" * 251},
    ],
)
def test_invalid_filters(client, params):
    with patch.object(orders, "fetch") as fetch:
        assert client.get(url, params=params).status_code == 422
        fetch.assert_not_called()


def test_old_extension_does_not_display_unfiltered_results(client):
    with patch.object(
        orders, "fetch", return_value=dict(page=1, page_size=25, total=1, orders=[row()])
    ):
        assert client.get(url).status_code == 200
        assert client.get(url, params={"project": "Online"}).status_code == 503
        assert client.get(url, params={"sort": "amount"}).status_code == 503


@pytest.fixture
def tracking_session(client):
    from sqlalchemy import create_engine
    from sqlalchemy.dialects.postgresql import JSONB
    from sqlalchemy.ext.compiler import compiles
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from app.fedex.model import FedexDocument
    from app.models import EmsDocument

    @compiles(JSONB, "sqlite")
    def json_as_text(type_, compiler, **kw):
        return "JSON"

    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    EmsDocument.__table__.create(engine)
    from app.services.delivery import ShipmentStatus

    FedexDocument.__table__.create(engine)
    ShipmentStatus.__table__.create(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)

    def get_session():
        with session() as db:
            yield db

    client.app.dependency_overrides[get_db] = get_session
    yield session
    engine.dispose()


def test_order_tracking_by_uuid_and_storage_failure(client, tracking_session):
    from app.fedex.model import FedexDocument
    from app.models import EmsDocument
    from app.services.delivery import ShipmentStatus

    session = tracking_session
    a, b, c = row(), row(), row()
    with session() as db:
        for i, (order, mode, state, track, pay) in enumerate([
            (a, "production", "saving", "EG000000001KR", "12"),
            (b, "production", "ready", "UP000000001KR", "12"),
            (c, "dev", "ready", "MG000000001KR", "12"),
            (c, "preview", "ready", "EG000000002KR", "12"),
            (c, "production", "uncertain", "EG000000003KR", "12"),
            (c, "production", "rejected", "UP000000004KR", "12"),
            (c, "production", "ready", "PW000000001KR", "12"),
            (c, "production", "ready", "EG000000004KR", "10"),
        ]):
            db.add(EmsDocument(invoice_id=order["id"], mode=mode, state=state,
                fingerprint=str(i), snapshot="unused",
                receipt={"tracking": track, "prcpaymethcd": pay, "onec_sync": "pending",
                         "has_postage_free_label": True,
                         "fee": "40000", "usd_per_krw": "0.00075"}))
        db.add(EmsDocument(invoice_id=a["id"], mode="production", state="ready",
            fingerprint="old", snapshot="unused", receipt={"tracking": "EG000000005KR",
            "prcpaymethcd": "12", "onec_sync": "synced", "replaced_by": "next"}))
        db.commit()

    page = dict(page=1, page_size=25, total=3, orders=[a, b, c])
    with patch.object(orders, "fetch", return_value=page) as fetch:
        data = client.get(url).json()["orders"]
        assert [o["tracking"] for o in data] == ["EG000000001KR", "UP000000001KR", ""]
        assert [o["latest_tracking"] for o in data] == ["EG000000001KR", "UP000000001KR", ""]
        assert all("shipping_receipts" not in o for o in data)
        assert data[0]["latest_delivery"] == data[0]["ems_delivery"]
        assert data[2]["latest_delivery"] is None
        assert data[0]["ems_sync"] == "pending" and data[2]["ems_sync"] == ""
        assert data[0]["delivery"] == data[0]["ems_delivery"]
        assert data[0]["delivery"]["status"] == "pending" and data[2]["delivery"] is None
        with session.begin() as db:
            db.add(ShipmentStatus(document_id=data[0]["delivery"]["document_id"],
                                  invoice_id=a["id"], tracking="EG000000001KR", status="delivered"))
        assert data[0]["fee_krw"] == "40000" and data[0]["fee_usd"] == "30.00"
        assert data[0]["latest_fees"] == {"KRW": "40000", "USD": "30.00"}
        assert data[2]["fee_krw"] == data[2]["fee_usd"] == ""
        assert data[2]["latest_fees"] == {}
        assert fetch.call_count == 1
        fetch.return_value = detail() | a | {"tracking": ""}
        d = client.get(url + "/" + a["id"]).json()
        assert d["tracking"] == d["ems_tracking"] == "EG000000001KR"
        current, previous = d["shipping_receipts"]
        assert current["has_postage_free_label"] and not previous["has_postage_free_label"]
        assert current["fees"] == {"KRW": "40000", "USD": "30.00"}
        assert current["carrier"] == "ems" and current["delivery"]["status"] == "delivered"
        assert current["tracking"] == d["latest_tracking"] and not current["archived"]
        assert previous["tracking"] == "EG000000005KR" and previous["archived"] == "replaced"
        assert previous["fees"] == {} and previous["delivery"]["status"] == "pending"
        fetch.return_value["tracking"] = "previous"
        d = client.get(url + "/" + a["id"]).json()
        assert d["tracking"] == "previous" and d["ems_sync"] == "conflict"
        assert d["delivery"] is None and d["ems_delivery"]["status"] == "delivered"
        assert d["ems_tracking"] == "EG000000001KR"
        with session() as db:
            for status, track in [("cancelled", "111111111111"), ("ready", "222222222222")]:
                db.add(FedexDocument(invoice_id=c["id"], state=status, tracking=track,
                                     service="INTERNATIONAL_ECONOMY", duties="DDU", invoice="ETD",
                                     snapshot="encrypted", onec_sync="pending"))
            db.commit()
        fetch.return_value = page
        result = client.get(url).json()["orders"][-1]
        assert result["fedex_tracking"] == result["tracking"] == "222222222222"
        assert result["latest_tracking"] == result["fedex_tracking"]
        assert result["latest_delivery"] == result["fedex_delivery"]
        assert result["latest_fees"] == {}
        assert result["fedex_sync"] == "pending"
        fetch.return_value = detail() | c
        history = client.get(url + "/" + c["id"]).json()["shipping_receipts"]
        assert [doc["tracking"] for doc in history] == ["222222222222", "111111111111"]
        assert history[0]["fees"] == {} and not history[0]["has_invoice"]
        assert history[1]["archived"] == "cancelled"


@pytest.mark.parametrize(("newest", "charge", "expected_fees"), [
    ("ems", {"USD": "58.50"}, {"KRW": "40000", "USD": "28.00"}),
    ("fedex", {"USD": "58.50"}, {"KRW": "78000", "USD": "58.50"}),
    ("fedex", {"KRW": "65400"}, {"KRW": "65400", "USD": "49.05"}),
    ("fedex", {}, {}),  # Neither the older EMS fee nor the invoice's shipping amount applies.
])
def test_latest_tracking_follows_issue_time_not_sync_or_scan(
    client, tracking_session, monkeypatch, newest, charge, expected_fees,
):
    from app.core.security import encrypt
    from app.fedex.model import FedexDocument
    from app.models import EmsDocument
    from app.services.delivery import ShipmentStatus

    order, manual = row(), row()
    monkeypatch.setattr("app.ems.money.delivery_rate", lambda: "0.00075")
    issued = datetime(2026, 2, 1, 10, tzinfo=UTC)
    ems, fedex = "EG000000011KR", "123456789012"
    previous, expected = (fedex, ems) if newest == "ems" else (ems, fedex)
    order["tracking"] = previous
    manual["tracking"] = "external"
    invoice = order["id"]
    fedex_id = str(uuid4())
    snapshot = encrypt({"carrier_charge": charge, "shipping_cents": 550}, fedex_id)
    with tracking_session.begin() as db:
        docs = [
            EmsDocument(invoice_id=invoice, mode="production", state="ready",
                        fingerprint="ems", snapshot="unused",
                        receipt={"tracking": ems, "prcpaymethcd": "12",
                                 "fee": "40000", "usd_per_krw": "0.0007"},
                        created_at=issued + timedelta(minutes=int(newest == "ems"))),
            FedexDocument(id=fedex_id, invoice_id=invoice, state="saving", tracking=fedex,
                          service="INTERNATIONAL_ECONOMY", duties="DDU", invoice="ETD",
                          snapshot=snapshot, onec_sync="pending", has_invoice=True,
                          created_at=issued + timedelta(minutes=int(newest == "fedex"))),
        ]
        db.add_all(docs)
        db.flush()
        for doc, track in zip(docs, (ems, fedex), strict=True):
            db.add(ShipmentStatus(
                document_id=doc.id, invoice_id=invoice, tracking=track,
                status="delivered" if track == previous else "in_transit",
                checked_at=issued + timedelta(hours=4 if track == previous else 2),
            ))
        db.add(FedexDocument(invoice_id=invoice, state="cancelled", tracking="123456789013",
                             service="INTERNATIONAL_ECONOMY", duties="DDU", invoice="ETD",
                             snapshot="unused", created_at=issued + timedelta(hours=1)))

    page = dict(page=1, page_size=25, total=2, orders=[order, manual])
    with patch.object(orders, "fetch", return_value=page), patch.object(
        orders, "fedex_charge", wraps=orders.fedex_charge,
    ) as read_charge:
        primary, external = client.get(url).json()["orders"]
    assert read_charge.call_count == int(newest == "fedex")
    assert primary["latest_fees"] == expected_fees and external["latest_fees"] == {}
    assert primary["latest_tracking"] == expected
    assert primary["latest_delivery"] == primary[newest + "_delivery"]
    assert primary["latest_delivery"]["status"] == "in_transit"
    assert primary["tracking"] == previous and primary["delivery"]["status"] == "delivered"
    assert (primary["ems_tracking"], primary["fedex_tracking"]) == (ems, fedex)
    assert external["tracking"] == "external"
    assert external["latest_tracking"] == "" and external["latest_delivery"] is None
    with patch.object(orders, "fetch", return_value=detail() | order):
        card = client.get(f"{url}/{invoice}").json()
        labels = card["shipping_receipts"]
    assert card["latest_fees"] == labels[0]["fees"] == expected_fees
    assert [doc["tracking"] for doc in labels] == [expected, "123456789013", previous]
    assert labels[0]["delivery"] == primary["latest_delivery"]
    assert labels[1]["archived"] == "cancelled" and labels[1]["fees"] == {}
    assert labels[2]["delivery"]["status"] == "delivered"
    fedex_doc = next(doc for doc in labels if doc["id"] == fedex_id)
    assert fedex_doc["fees"] == (expected_fees if newest == "fedex" else charge)
    assert fedex_doc["has_invoice"]
    assert "snapshot" not in fedex_doc and "shipping_cents" not in fedex_doc
    with patch.object(orders, "fetch", return_value=detail() | manual):
        assert client.get(url + "/" + manual["id"]).json()["shipping_receipts"] == []


def test_order_declared_goods_per_tracking_number(client, tracking_session):
    from app.core.security import encrypt
    from app.fedex.model import FedexDocument
    from app.models import EmsDocument

    order = detail()
    issued = datetime(2026, 2, 3, 10, tzinfo=UTC)
    first, second = str(uuid4()), str(uuid4())
    item = dict(part="001-NEW", qty=3, description="Seal", cents=100, grams=70,
                hs="012345", origin="KR")
    saved = {"parcel": {"items": [item], "recipient": {"email": "hidden@test.invalid"}},
             "itemized": True, "shipping_cents": 555}
    old = encrypt(saved, first)  # Existing itemized receipt, without explicit unit prices.
    new = encrypt({**saved, "parcel": {"items": [item | {"qty": 2, "cents": 245}], "gross": 2375},
                   "onec_package": {"weight_kg": 2.375, "fedex_package_type": "FEDEX_PAK",
                                    "length": 40, "width": 25, "height": 16},
                   "customs_cents": 245, "unit_usd": ["1.225000"],
                   "product_ids": [{"mpid": "001-NEW_MOBS"}]}, second)
    with tracking_session.begin() as db:
        db.add(EmsDocument(id=first, invoice_id=order["id"], mode="production", state="ready",
                           fingerprint="ems", snapshot=old, created_at=issued,
                           receipt={"tracking": "EG000000011KR", "prcpaymethcd": "12",
                                    "replaced_by": second}))
        db.add(FedexDocument(id=second, invoice_id=order["id"], state="ready", snapshot=new,
                             tracking="123456789012", service="INTERNATIONAL_ECONOMY",
                             duties="DAP", invoice="ETD", created_at=issued + timedelta(days=1)))
    with patch.object(orders, "fetch", return_value=order):
        response = client.get(f"{url}/{order['id']}")
    assert response.status_code == 200 and "hidden@test.invalid" not in response.text
    assert response.json()["items"][0]["part"] == "A"
    current, previous = response.json()["shipping_receipts"]
    assert current["package_summary"] == "FedEx Pak · 2375 г · 40 × 25 × 16 см"
    assert previous["package_summary"] == ""
    assert current["customs"] == {"total_cents": 245, "items": [
        item | {"qty": 2, "cents": 245, "unit_usd": "1.225000", "sku": "001-NEW_MOBS"}
    ]}
    assert previous["customs"] == {"total_cents": 100, "items": [
        item | {"unit_usd": "0.333333", "sku": ""}
    ]}
    assert orders.declaration(saved | {"itemized": False}, ems=True) is None
    assert orders.declaration(saved | {"customs_cents": 101}) is None


def test_carrier_currency_fallback_and_rounding(monkeypatch):
    from app.ems.money import converted_charge

    monkeypatch.setattr("app.ems.money.delivery_rate", lambda: "")
    assert converted_charge({"KRW": "30000"}) == {"KRW": "30000"}
    assert converted_charge({"USD": "27.50"}) == {"USD": "27.50"}
    assert converted_charge({"USD": "1.01"}, "0.0008") == {"USD": "1.01", "KRW": "1263"}
    assert converted_charge({"KRW": "10010"}, "0.0005") == {"KRW": "10010", "USD": "5.01"}
    assert converted_charge({"EUR": "17"}, "0.0008") == {"EUR": "17"}


def test_quote_requires_order_access_and_matching_id(client):
    order = detail()
    path = f"{url}/{order['id']}/delivery"
    with patch.object(orders, "fetch", return_value=detail()) as read, patch(
        "app.shop.orders.provider"
    ) as provider:
        assert client.post(path).status_code == 502
        client.app.dependency_overrides[current_user] = lambda: SimpleNamespace(role="staff")
        assert client.post(path).status_code == 403
        assert read.call_count == 1
        provider.assert_not_called()


@pytest.mark.parametrize("code", ["FEDEX_BOX", "FEDEX_PAK", "FEDEX_TUBE", "FedEx Pak"])
def test_quote_with_standard_1c_packaging(client, code):
    order = detail() | dict(fedex_package_type=code, weight_kg="1.25")
    order["items"] = [dict(order["items"][0], qty=1)]
    with patch.object(orders, "fetch", return_value=order), patch(
        "app.shop.orders.provider", return_value=[{"name": "FedEx", "amount": "35", "currency": "USD"}]
    ) as provider:
        path = f"{url}/{order['id']}/delivery"
        assert client.post(path, json={"fedex_package_type": "INJECTED"}).status_code == 422
        result = client.post(path).json()
        expected = code.upper().replace(" ", "_")
        assert not result["missing"] and result["order"]["fedex_packaging"]["code"] == expected
        assert result["order"]["packaging_type"] == expected
        parcel = provider.call_args.args[1]
        assert parcel["fedex_package_type"] == expected and "cm" not in parcel
        order["length"] = 20
        assert not client.post(path).json()["missing"]
        parcel = provider.call_args.args[1]
        assert parcel["fedex_package_type"] == expected and "cm" not in parcel
        order.update(width=15, height=10)
        assert client.post(path).json()["order"]["fedex_packaging"]["code"] == expected
        parcel = provider.call_args.args[1]
        assert parcel["cm"] == ["20", "15", "10"] and parcel["fedex_package_type"] == expected
        order["fedex_package_type"] = "YOUR_PACKAGING"
        assert client.post(path).json()["order"]["fedex_packaging"] is None
        parcel = provider.call_args.args[1]
        assert parcel["cm"] == ["20", "15", "10"] and "fedex_package_type" not in parcel


@pytest.mark.parametrize("packaging_type", ["YOUR_PACKAGING", "FEDEX_TUBE"])
def test_quote_uses_erp_measurements_without_changing_order(client, packaging_type):
    order = detail() | dict(fedex_package_type="FEDEX_BOX", currency="USD")
    order["items"] = [dict(order["items"][0], qty=2)]
    package = dict(packaging_type=packaging_type, gross=1234, length=34, width=21, height=9)
    with patch.object(orders, "fetch", return_value=order) as read, patch(
        "app.shop.orders.provider", return_value=[{"name": "EMS", "amount": "25000", "service": "31"}]
    ) as provider:
        response = client.post(f"{url}/{order['id']}/delivery", json=package)
        assert response.status_code == 200
        result = response.json()
        assert not result["missing"] and result["options"][0]["service"] == "31"
        assert result["order"]["packaging_type"] == "FEDEX_BOX"
        assert result["order"]["weight_kg"] is None and result["order"]["length"] == "0"
        assert read.call_count == 1 and read.call_args.args[1] == {"id": order["id"]}
        expected = {
            "country": "DE", "city": "", "region": "", "postal": "", "kg": "1.234",
            "cm": ["34", "21", "9"], "value": "3.00", "quantity": 2, "currency": "USD",
        }
        if packaging_type != "YOUR_PACKAGING":
            expected["fedex_package_type"] = packaging_type
        provider.assert_called_once_with("order-rates", expected)


def test_quote_branded_package_can_omit_all_sides_for_fedex_only(client):
    order = detail() | dict(weight_kg="0.5", length=20, width=15, height=10)
    rates = [
        {"name": "FedEx", "amount": "35", "service": "FEDEX_INTERNATIONAL_PRIORITY"},
        {"name": "EMS", "error": "Для расчёта укажите длину, ширину и высоту в 1С."},
    ]
    with patch.object(orders, "fetch", return_value=order), patch(
        "app.shop.orders.provider", return_value=rates
    ) as provider:
        package = dict(packaging_type="FEDEX_PAK", gross=1, length=0, width=0, height=0)
        result = client.post(f"{url}/{order['id']}/delivery", json=package).json()
        assert not result["missing"] and result["order"]["weight_kg"] == "0.5"
        assert result["options"][0]["service"] == "FEDEX_INTERNATIONAL_PRIORITY"
        assert "длину" in result["options"][1]["error"] and "1С" not in result["options"][1]["error"]
        parcel = provider.call_args.args[1]
        assert parcel["fedex_package_type"] == "FEDEX_PAK" and "cm" not in parcel
        assert parcel["kg"] == "0.001"


@pytest.mark.parametrize("patch_data", [
    {"gross": 0}, {"gross": True}, {"gross": 10000000}, {"length": 1.1}, {"width": -1},
    {"height": 10000}, {"length": 0}, {"length": 0, "width": 0, "height": 0},
    {"packaging_type": "FEDEX_BOX", "height": 0}, {"packaging_type": "UNSUPPORTED"},
    {"packaging_type": "INVALID"}, {"country": "US"}, {"currency": "EUR"}, {"value": "1"},
])
def test_quote_rejects_bad_package_and_extra_order_fields(client, patch_data):
    order = detail()
    package = dict(packaging_type="YOUR_PACKAGING", gross=2000, length=12, width=8, height=7)
    with patch.object(orders, "fetch", return_value=order), patch("app.shop.orders.provider") as provider:
        result = client.post(f"{url}/{order['id']}/delivery", json=package | patch_data)
        assert result.status_code == 422
        provider.assert_not_called()


def test_quote_rereads_header_after_missing_values_and_sends_only_totals(client):
    order = detail()
    order["country"] = ""
    path = f"{url}/{order['id']}/delivery"
    rates = [
        {"name": "FedEx", "service": "INTERNATIONAL_ECONOMY", "error": "No city"},
        {"name": "EMS", "service": "31", "amount": "25000", "currency": "KRW", "days_min": 2, "days_max": 4},
        {"name": "EMS Premium", "service": "32", "amount": "35000", "currency": "KRW", "days_max": 2},
        {"name": "FedEx Priority", "service": "FEDEX_INTERNATIONAL_PRIORITY", "amount": "35", "currency": "USD"},
        {"name": "FedEx Other", "service": "UNSUPPORTED", "amount": "32", "currency": "USD"},
    ]
    with patch.object(orders, "fetch", return_value=order) as read, patch(
        "app.shop.orders.provider", return_value=rates
    ) as provider:
        assert client.post(path, json={"weight_kg": 100, "country": "US"}).status_code == 422
        response = client.post(path)
        assert response.status_code == 200
        assert len(response.json()["missing"]) == 5
        assert response.json()["options"] == []
        provider.assert_not_called()
        order.update(country="DE", weight_kg="1.25", length=20, width=15, height=10)
        order["items"] = [dict(order["items"][0], qty=2)] * 2
        response = client.post(path)
        assert response.status_code == 200
        assert response.json()["missing"] == []
        assert [x["name"] for x in response.json()["options"]] == [x["name"] for x in rates]
        assert [x["service"] for x in response.json()["options"]] == [
            None, "31", "32", "FEDEX_INTERNATIONAL_PRIORITY", None,
        ]
        assert response.json()["order"]["shipping"] == "0.41"
        assert read.call_count == 2 and read.call_args.args[1] == {"id": order["id"]}
        provider.assert_called_once_with("order-rates", {
            "country": "DE", "city": "", "region": "", "postal": "", "kg": "1.25",
            "cm": ["20", "15", "10"], "value": "6.00", "quantity": 4, "currency": "",
        })
        provider.return_value = [{"amount": "bad"}]
        assert client.post(path).status_code == 503


@pytest.mark.parametrize("code,label", [
    ("643", "руб."), ("410", "₩"), ("840", "USD"), ("", ""), ("LOCAL", "у.е."),
])
def test_quote_is_independent_of_invoice_currency(client, code, label):
    order = detail()
    order.update(currency=code, currency_name=label, country="AU", weight_kg="1.25",
                 length=20, width=15, height=10)
    order["recipient"].update(city="Sydney", postal="2000")
    order["items"] = [dict(order["items"][0], qty=2, amount="10.25")]
    rates = [{"name": "FedEx", "amount": "35", "currency": "USD"}]
    with patch.object(orders, "fetch", return_value=order), patch(
        "app.shop.orders.provider", return_value=rates
    ) as provider:
        path = f"{url}/{order['id']}/delivery"
        assert client.post(path, json={"currency": "EUR", "value": "1"}).status_code == 422
        result = client.post(path)
    assert result.status_code == 200
    data = result.json()
    assert data["order"]["currency"] == code and data["order"]["currency_name"] == label
    assert data["options"][0]["amount"] == "35"
    parcel = provider.call_args.args[1]
    assert parcel["quantity"] == 2
    assert parcel["currency"] == ("USD" if code == "840" else "")
    assert "client" not in parcel and "recipient" not in parcel


def test_receipts_and_hidden_buyer_contacts(client):
    record = detail()
    record.update(receipt_status="ok", client_emails=["hidden"], client_phones=["hidden"])
    record["items"] = [dict(record["items"][0], qty=2, received_qty=x) for x in [2, 1, 0, 3]]
    record["extra_received"] = [dict(part="Extra", kind="A", description="Extra", received_qty=4)]
    path = url + "/" + record["id"]
    with patch.object(orders, "fetch", return_value=record):
        data = client.get(path).json()
        assert "client_emails" not in data and "client_phones" not in data
        assert [x["received_qty"] for x in data["items"]] == ["2", "1", "0", "3"]
        assert data["extra_received"][0]["received_qty"] == "4"
        for state in ("forbidden", "unavailable", "legacy"):
            record["receipt_status"] = state
            result = client.get(path).json()
            assert result["receipt_status"] == state
            assert not result["extra_received"]
            assert all(i["received_qty"] is None for i in result["items"])


def test_quote_calendar():
    from datetime import date

    dispatch = date(2026, 12, 18)  # Friday
    for low, high, expected in [(0, 5, 25), (2, 4, 24), (1, 1, 21)]:
        r = orders.DeliveryOption(name="test", days_min=low, days_max=high)
        orders.set_delivery_date(r, dispatch)
        assert r.delivery_date == date(2026, 12, expected) and r.calculated_date
    r = orders.DeliveryOption(name="test", days_max=5, delivery_date=date(2026, 12, 20))
    orders.set_delivery_date(r, dispatch)
    assert r.delivery_date == date(2026, 12, 20) and not r.calculated_date
    r = orders.DeliveryOption(name="test")
    orders.set_delivery_date(r, dispatch)
    assert r.delivery_date is None


def test_order_conversations_match_only_exact_contacts_active_mailbox_and_messages():
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import Session

    from app.services import order_dialogs as links

    order = orders.Detail.model_validate(detail())
    order.client_emails = [" TEST@EXAMPLE.INVALID "]
    order.recipient.email = "recipient@example.invalid"
    order.client_phones = ["1234"]
    with Session(create_engine("sqlite://")) as db, patch.object(
        links, "connected_channel", return_value="active"
    ), patch.object(links, "connection_settings", return_value=((), "config")), patch.object(
        links, "channel_links", return_value={"1": [
            {"id": "2"}, {"id": "2"}, {"id": "3"}, {"id": "4"}, {"id": "5"}
        ]}
    ) as cross, patch.object(links, "whatsapp_by_email", return_value=[]):
        db.execute(text("create table conversations (id text, chat_type text, channel_id text, "
                        "chat_id text, name text, phone text, customer_id text)"))
        db.execute(text("create table customer_identities (type text, value text, customer_id text, "
                        "verified boolean)"))
        db.execute(text("create table messages (id text, conversation_id text, direction text, "
                        "author_type text, is_private_note boolean, deleted boolean default false)"))
        db.execute(text("""insert into conversations values
            ('1','email','active','test@example.invalid','','','a'),
            ('2','whatsapp','chat','full','','','b'),
            ('3','whatsapp','chat','empty','','','b'),
            ('4','email','old','test@example.invalid','','','c'),
            ('5','whatsapp','chat','note','','','b'),
            ('6','email','active','recipient@example.invalid','','','d'),
            ('7','whatsapp','chat','1234','','1234','e')"""))
        db.execute(text("""insert into messages (id, conversation_id, direction, author_type, is_private_note) values
            ('m1','1','in','customer',false), ('m2','2','out','user',false),
            ('m4','4','in','customer',false), ('m5','5','in','user',true),
            ('m6','6','in','customer',false), ('m7','7','in','customer',false)"""))
        result = links.order_dialogs(db, order)
        assert [x["id"] for x in result] == ["1", "2"]
        assert [r.id for r in cross.call_args.args[1]] == ["1"]
        order.client_emails = ["unrelated@example.invalid"]
        assert links.order_dialogs(db, order) == []


def test_order_phone_matching_requires_full_contact():
    import phonenumbers

    from app.services.order_dialogs import contacts

    order = orders.Detail.model_validate(detail())
    example = phonenumbers.example_number("DE")
    order.recipient.phone = phonenumbers.format_number(example, phonenumbers.PhoneNumberFormat.NATIONAL)
    e164 = phonenumbers.format_number(example, phonenumbers.PhoneNumberFormat.E164)
    assert contacts(order) == (set(), {e164})
    order.recipient.phone = e164[-5:]
    assert contacts(order) == (set(), set())
    order.client_phones = ["00" + e164[1:]]
    order.client_emails = [" Buyer@Example.invalid "]
    assert contacts(order) == ({"buyer@example.invalid"}, {e164})


def test_register_uses_one_request_without_disclosing_contacts(client):
    a = dict(row(), client_emails=["a@example.invalid"], client_phones=["hidden"],
             recipient_email="fallback@example.invalid", recipient_phone="hidden")
    b = row()
    link = dict(id="x", channel="email", label="First")
    with patch.object(orders, "fetch", return_value=dict(
        page=1, page_size=25, total=2, orders=[a, b],
    )) as fetch, patch.object(orders, "register_dialogs") as lookup:
        def resolve(db, rows):
            assert rows[0].client_emails == a["client_emails"]
            return {rows[0].id: [link]}
        lookup.side_effect = resolve
        data = client.get(url).json()["orders"]
        assert [x["linked_dialogs"] for x in data] == [[link], []]
        for key in ("client_emails", "client_phones", "recipient_email", "recipient_phone"):
            assert key not in data[0] and key not in data[1]
        fetch.assert_called_once()
        assert fetch.call_args.args[1]["contacts"] == 1
        lookup.assert_called_once()


def test_register_same_buyer_different_orders_and_overlapping_channels():
    import phonenumbers

    from app.services import order_dialogs as links

    number = phonenumbers.format_number(
        phonenumbers.example_number("DE"), phonenumbers.PhoneNumberFormat.E164
    )
    a, b, c, d, e = (orders.Summary.model_validate(row()) for _ in range(5))
    a.number, b.number = "A-1", "B-2"
    a.client_emails = ["FIRST@example.invalid"]
    b.client_emails = ["first@example.invalid"]
    c.client_emails = ["second@example.invalid"]
    d.client_phones = [number]
    e.recipient_email = "unknown@example.invalid"
    a.recipient_phone = number

    def dialog(i, chat_id, medium="email", customer=None):
        return SimpleNamespace(id=i, chat_type=medium, chat_id=chat_id, phone="",
                               customer_id=customer, name="")
    direct = [
        dialog("m", "first@example.invalid"),
        dialog("w", "other", "whatsapp"),
        dialog("n", number[1:], "whatsapp"),
        dialog("p", "third@example.invalid", customer="verified"),
    ]
    cross = {"m": [{"id":"w"}, {"id":"shared"}], "w": [{"id":"m"}],
             "p": [{"id":"shared"}]}
    db = Mock()
    db.execute.side_effect = [[("verified", "second@example.invalid")], direct,
                              [dialog("shared", "other-2", "whatsapp")]]
    with patch.object(links, "connected_channel", return_value="active"), patch.object(
        links, "connection_settings", return_value=((), "config")
    ), patch.object(links, "whatsapp_by_email", return_value=[("w", "first@example.invalid")]), \
            patch.object(links, "channel_links", return_value=cross) as expand:
        result = links.register_dialogs(db, [a, b, c, d, e])
        expand.assert_called_once()
        assert db.execute.call_count == 3
        assert [item["id"] for item in result[a.id]] == ["m", "w", "shared"]
        assert result[b.id] == result[a.id]
        assert [item["id"] for item in result[c.id]] == ["p", "shared"]
        assert [item["id"] for item in result[d.id]] == ["n"]
        assert e.id not in result
        assert links.register_dialogs(db, []) == {}


def test_procurement_page_filter_and_private_items(client):
    order = row() | dict(status="Заказ принят", supply_items=[
        dict(part="001", kind="A", kind_name="Type", qty=3, received_qty=0)
    ])
    page = dict(page=1, page_size=6, total=1, orders=[order],
                filters=dict(projects=[], countries=[], statuses=["Заказ принят"]))
    with patch.object(orders, "fetch", return_value=page) as read:
        result = client.get(url, params={"status": "Заказ принят", "procurement": 1, "page_size": 6})
        assert result.status_code == 200
        assert read.call_args.args[1]["procurement"] == 1
        assert read.call_args.args[1]["status"] == "Заказ принят"
        item = result.json()["orders"][0]
        assert "supply_items" not in item
        assert item["procurement"]["free"] == 3
        assert item["procurement"]["status"] == "К закупке"
        del order["supply_items"]
        assert client.get(url, params={"procurement": 1, "page_size": 6}).json()["orders"][0]["procurement"] is None
