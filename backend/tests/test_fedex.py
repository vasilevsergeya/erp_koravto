"""No network, carrier bookings, S3 writes or live invoices."""

import base64
from datetime import UTC, date, datetime
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from reportlab.pdfgen.canvas import Canvas
from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.auth import current_user
from app.core.db import get_db
from app.ems import api as ems
from app.ems.tracking import write_tracking
from app.fedex import api, shipment, tracking
from app.fedex.model import FedexDocument
from app.models import AuditEvent, User
from app.services.delivery import ShipmentStatus

TRACK = "123456789012"
NEXT = "123456789013"
LABEL = b"%PDF-1.4\nmock-label\n%%EOF"
INVOICE = b"%PDF-1.4\nmock-invoice\n%%EOF"


@compiles(JSONB, "sqlite")
def json_as_text(type_, compiler, **kw):
    return "JSON"


def response(track=TRACK, etd=True):
    label = {"contentType": "LABEL", "encodedLabel": base64.b64encode(LABEL).decode()}
    invoice = {"contentType": "COMMERCIAL_INVOICE", "encodedLabel": base64.b64encode(INVOICE).decode()}
    return {"output": {"transactionShipments": [{
        "masterTrackingNumber": track, "shipmentDocuments": [invoice] if etd else [],
        "pieceResponses": [{"trackingNumber": track, "packageDocuments": [label]}],
    }]}}


class Storage:
    def __init__(self):
        self.items = {}
        self.fail = False

    def put_object(self, **args):
        if self.fail:
            raise OSError
        assert args["Key"].startswith("pdf_ems/fedex/") and args["ServerSideEncryption"] == "AES256"
        self.items[args["Key"]] = args["Body"]

    def get_object(self, **args):
        return {"Body": BytesIO(self.items[args["Key"]])}


@pytest.fixture
def case(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for table in (User, AuditEvent, FedexDocument, ShipmentStatus):
        table.__table__.create(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)

    def get_session():
        with session() as db:
            yield db

    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[get_db] = get_session
    client = TestClient(app)
    url = "/api/fedex/invoices/" + str(uuid4())
    assert client.get(url).status_code == 401
    user = SimpleNamespace(role="manager", id=str(uuid4()))
    app.dependency_overrides[current_user] = lambda: user
    sender, p = ems.example()
    inv = SimpleNamespace(number="00НФ-001234", date="2026-11-30", channel="TEST", tracking="",
                          carrier="FedEx", currency="840", closed=False, returns=False, fedex_package_type="",
                          fedex_street_lines=[], tracking_package_write=True,
                          shipping=Decimal("8.15"), amount=Decimal("50.25"),
                          items=[SimpleNamespace(part=i.part, amount=Decimal(i.cents) / 100,
                                                 kind="000000001", kind_name="MOBS")
                                 for i in p.items])
    exporter = sender.model_dump() | dict(name="Test Export Co", registration="000-00-00000", email="fedex@example.com")
    monkeypatch.setattr(ems, "direct_secret", lambda db, key: exporter if key == "fedex.exporter" else "")
    monkeypatch.setattr(ems.invoices, "now", lambda: datetime(2026, 12, 2, 15, 0, tzinfo=UTC))
    monkeypatch.setattr(shipment.valuation, "rate", lambda currency: (date(2026, 12, 2), Decimal("0.90")))
    monkeypatch.setattr(api.invoices, "load", lambda db, ident: (inv, p))
    monkeypatch.setattr(ems, "settings", lambda db: SimpleNamespace(sender=sender))
    monkeypatch.setattr(tracking, "check_replacement", lambda *a, **k: True)
    monkeypatch.setattr(tracking, "connection_settings", lambda db: (("url", "u", "p"), None))
    write = Mock(return_value="synced")
    monkeypatch.setattr(tracking, "write_tracking", write)
    provider = Mock(return_value=response())
    monkeypatch.setattr(api, "provider", provider)
    storage = Storage()
    monkeypatch.setattr(api, "bucket", lambda: "mock")
    monkeypatch.setattr(api, "s3_client", lambda: storage)

    def body():
        data = client.get(url).json()
        return dict(parcel=data["parcel"], revision=data["revision"], service="INTERNATIONAL_ECONOMY",
                    duties="DDP", invoice="ETD", confirm=True)
    return SimpleNamespace(client=client, url=url + "/documents", user=user, body=body, inv=inv,
                           provider=provider, write=write, storage=storage, session=session, parcel=p, exporter=exporter)


@pytest.mark.parametrize("manual", [False, True])
def test_fedex_preserves_short_1c_street_fields_and_edits(case, manual):
    lines = ["10 Example St", "Unit 3", "Door B"]
    case.inv.fedex_street_lines = lines
    case.parcel.recipient.street = " ".join(lines)
    case.parcel.country = "US"
    case.parcel.recipient.region = "ny"
    body = case.body()
    assert body["parcel"]["recipient"]["street"] == "\n".join(lines)
    assert case.parcel.recipient.street == " ".join(lines)
    expected = lines
    if manual:
        body["invoice"] = "MANUAL"
        expected = ["10 Example St", "Unit 5", "Door B"]
        body["parcel"]["recipient"]["street"] = "\r\n".join(expected)
    with patch.object(Canvas, "drawString", autospec=True) as draw:
        result = case.client.post(case.url, json=body)
        assert result.json()["state"] == "ready"
        if manual:
            assert set(expected) <= {c.args[3] for c in draw.call_args_list}
    address = case.provider.call_args.args[1]["shipment"]["recipients"][0]["address"]
    assert address["streetLines"] == expected
    assert address["stateOrProvinceCode"] == "NY"
    assert address["city"] == case.parcel.recipient.city
    assert address["postalCode"] == case.parcel.recipient.postal


def test_fedex_legacy_address_and_stale_line_breaks(case):
    street = "12 Great North Road Entrance B Suite 123 Floor 2"
    case.parcel.recipient.street = street
    body = case.body()
    lines = body["parcel"]["recipient"]["street"].splitlines()
    assert len(lines) == 2 and " ".join(lines) == street
    assert all(len(line) <= 35 for line in lines)
    case.inv.fedex_street_lines = ["12 Great North Road", "Entrance B", "Suite 123 Floor 2"]
    assert case.client.post(case.url, json=body).status_code == 409
    case.provider.assert_not_called()
    case.inv.fedex_street_lines = ["12 Great North Road", "", "Suite 123"]
    assert case.body()["parcel"]["recipient"]["street"] == "12 Great North Road\n\nSuite 123"


def test_fedex_street_boundaries_no_silent_truncation(case):
    assert shipment.street_lines("A" * 105) == ["A" * 35] * 3
    long = "One " * 12 + "\nUnit B\nBuilding C"
    assert " ".join(shipment.street_lines(long)) == " ".join(long.split())
    assert len(shipment.street_lines(long)) <= 3
    for bad in ("A" * 36, "One\n" + "B" * 36, "A" * 106, "One\nTwo\nThree\nFour", "Улица 1"):
        body = case.body()
        body["parcel"]["recipient"]["street"] = bad
        response = case.client.post(case.url, json=body)
        assert response.status_code == 422 and "адрес" in response.json()["detail"]
    case.provider.assert_not_called()


def test_fedex_manager_sees_full_overflow_and_can_fix_it(case):
    case.parcel.recipient.street = "X" * 110
    assert case.body()["parcel"]["recipient"]["street"].split("\n") == ["X" * 35, "X" * 35, "X" * 40]
    case.inv.fedex_street_lines = ["A" * 36, "", "Door C"]
    case.exporter["street"] = "Long Road " * 5 + "Floor 1"
    info = case.client.get(case.url.removesuffix("/documents")).json()
    assert info["sender_street_lines"] == shipment.street_lines(case.exporter["street"])
    assert "@" in info["address_chars"]["email"] and "@" not in info["address_chars"]["name"]
    body = case.body()
    assert body["parcel"]["recipient"]["street"] == "A" * 36 + "\n\nDoor C"
    result = case.client.post(case.url, json=body)
    assert result.status_code == 422 and "35" in result.json()["detail"]
    case.provider.assert_not_called()
    body["parcel"]["recipient"].update(street="A" * 35 + "\n\nDoor C", name="A & B O'Connor", email="test+2@example.com")
    assert case.client.post(case.url, json=body).json()["state"] == "ready"
    request = case.provider.call_args.args[1]["shipment"]
    assert request["recipients"][0]["address"]["streetLines"] == ["A" * 35, "Door C"]
    assert request["shipper"]["address"]["streetLines"] == info["sender_street_lines"]


@pytest.mark.parametrize("role,key,bad", [
    ("recipient", "name", "Тest"), ("recipient", "city", "München"), ("recipient", "street", "A;B"),
    ("recipient", "region", "서울"), ("recipient", "postal", "A#5"), ("recipient", "phone", "1234567x"),
    ("recipient", "email", "тest@example.org"), ("parcel", "tax_id", "1№2"),
    ("sender", "name", "Example—Ltd"), ("sender", "street", "10\u200bStreet"),
    ("sender", "city", "서울"), ("sender", "mobile", "1234567х"), ("sender", "registration", "123;"),
    ("sender", "email", "a@한글.kr"),
])
def test_fedex_bad_characters_block_before_registration(case, role, key, bad):
    if role == "sender":
        case.exporter[key] = bad
        assert case.client.get(case.url.removesuffix("/documents")).json()["sender"][key] == bad
    body = case.body()
    if role == "recipient":
        body["parcel"]["recipient"][key] = bad
    elif role == "parcel":
        body["parcel"][key] = bad
    result = case.client.post(case.url, json=body)
    assert result.status_code == 422 and "недопустимые символы" in result.json()["detail"]
    assert ("Отправитель" if role == "sender" else "Получатель") in result.json()["detail"]
    case.provider.assert_not_called()
    case.write.assert_not_called()


def test_fedex_sender_overflow_and_region_rejected_before_reissue(case):
    case.exporter["street"] = "A" * 106
    case.parcel.country = "US"
    body = case.body()
    body.update(reissue_of=str(uuid4()), confirm_reissue=True)
    body["parcel"]["recipient"]["region"] = "N1"
    result = case.client.post(case.url, json=body)
    assert result.status_code == 422
    assert "Отправитель · укажите адрес" in result.json()["detail"]
    assert "Получатель · регион · недопустимые" in result.json()["detail"]
    case.provider.assert_not_called()
    case.write.assert_not_called()


@pytest.mark.parametrize("code,label", [
    ("FEDEX_BOX", "FedEx Box"), ("FEDEX_PAK", "FedEx Pak"), ("FEDEX_TUBE", "FedEx Tube"),
])
@pytest.mark.parametrize("mode", ["ETD", "MANUAL"])
@pytest.mark.parametrize("dimensions", [(0, 0, 0), (20, 15, 10), (20, 0, 0)])
def test_fedex_packaging_ignores_1c_dimensions(case, code, label, mode, dimensions):
    case.inv.fedex_package_type = code
    case.parcel.length, case.parcel.width, case.parcel.height = dimensions
    info = case.client.get(case.url.removesuffix("/documents")).json()
    assert info["packaging"]["name"] == label and "см" in info["packaging"]["sizes"]
    assert tuple(info["parcel"][side] for side in ("length", "width", "height")) == dimensions
    assert (case.parcel.length, case.parcel.width, case.parcel.height) == dimensions
    with patch.object(Canvas, "drawString", autospec=True) as draw:
        result = case.client.post(case.url, json=case.body() | {"invoice": mode}).json()
        assert result["state"] == "ready" and result["has_invoice"]
        if mode == "MANUAL":
            assert any("Packaging   " + label in call.args[3] for call in draw.call_args_list)
    req = case.provider.call_args.args[1]["shipment"]
    assert req["packagingType"] == code
    line, = req["requestedPackageLineItems"]
    assert line["weight"]["value"] == .99 and "dimensions" not in line
    with case.session() as db:
        doc = db.get(FedexDocument, result["id"])
        assert api.decrypt(doc.snapshot, doc.id)["packaging_type"] == code


@pytest.mark.parametrize("code", ["", "OTHER", "YOUR_PACKAGING"])
def test_no_fedex_fallback_for_other_codes(case, code):
    case.inv.fedex_package_type = code
    case.parcel.length = case.parcel.width = case.parcel.height = 0
    assert case.client.post(case.url, json=case.body()).status_code == 422
    assert case.client.post(case.url, json=case.body() | {"packaging": "FEDEX_PAK"}).status_code == 422
    case.provider.assert_not_called()


@pytest.mark.parametrize("code", [
    "FEDEX_ENVELOPE", "FEDEX_SMALL_BOX", "FEDEX_MEDIUM_BOX", "FEDEX_LARGE_BOX",
    "FEDEX_EXTRA_LARGE_BOX", "FEDEX_10KG_BOX", "FEDEX_25KG_BOX",
])
def test_other_1c_fedex_types_preserve_exact_code(case, code):
    case.inv.fedex_package_type = code
    assert case.client.post(case.url, json=case.body()).json()["state"] == "ready"
    req = case.provider.call_args.args[1]["shipment"]
    assert req["packagingType"] == code
    assert "dimensions" not in req["requestedPackageLineItems"][0]


def test_unknown_packaging_cannot_silently_switch_to_custom(case):
    case.inv.fedex_package_type = "OTHER"
    body = case.body()
    body["parcel"].update(length=20, width=15, height=10)
    assert case.client.post(case.url, json=body).status_code == 422
    case.provider.assert_not_called()


def test_changed_1c_packaging_invalidates_form_and_overrides_submitted_dimensions(case):
    case.inv.fedex_package_type = "FEDEX_PAK"
    stale = case.body()
    case.inv.fedex_package_type = "FEDEX_TUBE"
    assert case.client.post(case.url, json=stale).status_code == 409
    case.provider.assert_not_called()
    edited = case.body()
    edited["parcel"].update(length=20, width=15, height=10)
    result = case.client.post(case.url, json=edited).json()
    assert result["state"] == "ready"
    req = case.provider.call_args.args[1]["shipment"]
    assert req["packagingType"] == "FEDEX_TUBE"
    assert "dimensions" not in req["requestedPackageLineItems"][0]
    with case.session() as db:
        doc = db.get(FedexDocument, result["id"])
        parcel = api.decrypt(doc.snapshot, doc.id)["parcel"]
        assert all(parcel[side] == 0 for side in ("length", "width", "height"))


@pytest.mark.parametrize("code", ["", "YOUR_PACKAGING", "Your Packaging"])
def test_1c_dimensions_for_own_packaging(case, code):
    case.inv.fedex_package_type = code
    body = case.body()
    assert case.client.post(case.url, json=body).json()["state"] == "ready"
    req = case.provider.call_args.args[1]["shipment"]
    assert req["packagingType"] == "YOUR_PACKAGING"
    for key in ("length", "width", "height"):
        assert req["requestedPackageLineItems"][0]["dimensions"][key] == body["parcel"][key] > 0


@pytest.mark.parametrize("gross", [799, 800, 990])
def test_known_weights_sent_unchanged(case, gross):
    case.parcel.gross = gross
    assert case.client.post(case.url, json=case.body()).json()["state"] == "ready"
    req = case.provider.call_args.args[1]["shipment"]
    assert req["requestedPackageLineItems"][0]["weight"]["value"] == gross / 1000
    rows = req["customsClearanceDetail"]["commodities"]
    assert [row["weight"]["value"] for row in rows] == [0.49, 0.31]


@pytest.mark.parametrize("country,expected", [
    ("DZ", {"signature": True, "letterhead": True}),
    ("GR", {"signature": True, "letterhead": True}),  # paperless, own invoice
    ("AL", {"signature": True, "letterhead": False}),
    ("GI", {"signature": False, "letterhead": True}),
    ("BR", None),  # paper copies required, FedEx generation supported
    ("AU", None),
])
def test_invoice_requirements(case, country, expected):
    case.parcel.country = country
    info = case.client.get(case.url.removesuffix("/documents")).json()
    assert info["manual_invoice"] == expected
    if expected:
        assert case.client.post(case.url, json=case.body()).status_code == 422
        case.provider.assert_not_called()
        case.write.assert_not_called()


def test_manual_invoice_with_corrected_weights(case):
    case.parcel.country = "DZ"
    case.provider.return_value = response(etd=False)
    body = case.body() | {"invoice": "MANUAL"}
    body["parcel"]["items"][0]["grams"] = 680
    assert case.client.post(case.url, json=body).json()["state"] == "ready"
    req = case.provider.call_args.args[1]["shipment"]
    assert "shipmentSpecialServices" not in req
    assert req["requestedPackageLineItems"][0]["weight"]["value"] == .99
    rows = req["customsClearanceDetail"]["commodities"]
    assert [(r["quantity"], r["weight"]["value"]) for r in rows] == [(2, .68), (1, .31)]
    assert case.parcel.items[0].grams == 490


def pdf(case, doc, name="label"):
    return case.client.get("/api/fedex/documents/" + doc["id"] + "/" + name + ".pdf")


@pytest.mark.parametrize("value", ["&&", "&amp;", "123+45", "套件 & Kit", "A" * 66 + "&B"])
def test_invalid_or_expanded_description_not_sent(case, value):
    body = case.body()
    body["parcel"]["items"][0]["description"] = value
    assert case.client.post(case.url, json=body).status_code == 422
    case.provider.assert_not_called()
    case.write.assert_not_called()


@pytest.mark.parametrize("duties,payer", [("DDP", "SENDER"), ("DAP", "RECIPIENT"), ("DDU", "RECIPIENT")])
@pytest.mark.parametrize("mode", ["ETD", "MANUAL"])
def test_issue(case, duties, payer, mode):
    case.provider.return_value = response(etd=mode == "ETD")
    data = case.body() | dict(duties=duties, invoice=mode)
    data["parcel"]["items"][0]["hs"] = "012345"
    data["parcel"]["items"][0]["description"] = "GASKET & CAP &amp; SEAL"
    doc = case.client.post(case.url, json=data).json()
    assert doc["tracking"] == TRACK and doc["state"] == "ready" and doc["onec_sync"] == "synced"
    route, packet = case.provider.call_args.args
    assert route == "fedex-ship" and packet["reference"] == doc["reference"]
    req = packet["shipment"]
    assert req["labelSpecification"] == {
        "imageType": "PDF", "labelStockType": "PAPER_85X11_TOP_HALF_LABEL",
        "labelFormatType": "COMMON2D",
    }
    assert req["requestedPackageLineItems"][0]["customerReferences"] == [
        {"customerReferenceType": "CUSTOMER_REFERENCE", "value": doc["reference"]}
    ]
    customs = req["customsClearanceDetail"]
    terms = "DDP" if payer == "SENDER" else "DAP"
    assert customs["commercialInvoice"]["shipmentPurpose"] == "SAMPLE"
    assert doc["duties"] == customs["commercialInvoice"]["termsOfSale"] == terms
    assert req["shipDateStamp"] == "2026-12-03"
    assert customs["commercialInvoice"]["customerReferences"] == [
        {"customerReferenceType": "INVOICE_NUMBER", "value": "KRV26120300001234"}
    ]
    assert req["shipper"]["contact"]["companyName"] == "Test Export Co"
    assert req["shipper"]["contact"]["emailAddress"] == "fedex@example.com"
    assert req["recipients"][0]["contact"]["emailAddress"] == "recipient@example.com"
    assert req["shipper"]["tins"] == [{"number": "000-00-00000", "tinType": "BUSINESS_NATIONAL"}]
    assert "REG NO: 000-00-00000" in customs["commercialInvoice"]["comments"][0]
    assert "M-PIDTEST-001_MOBS NS-PIDTEST-001 S-PIDNO" in customs["commercialInvoice"]["comments"][1]
    assert all("regulatoryDetails" not in row for row in customs["commodities"])
    assert case.write.call_args.args[2] == case.inv.number
    assert customs["dutiesPayment"]["paymentType"] == payer
    assert req["shippingChargesPayment"]["paymentType"] == "SENDER"
    assert "freightCharge" not in customs["commercialInvoice"]
    assert customs["totalCustomsValue"] == dict(currency="USD", amount=42.1)
    first, second = customs["commodities"]
    assert first["description"] == "GASKET AND CAP AND SEAL (TEST-001)"
    assert second["description"] == "Air filter (TEST-002)"
    assert [first["partNumber"], second["partNumber"]] == ["TEST-001", "TEST-002"]
    assert first["harmonizedCode"] == "012345" and second["harmonizedCode"] == "8421311000"
    assert first["quantity"] == 2 and first["unitPrice"]["amount"] == 13.2
    assert first["weight"]["value"] == .49 and first["customsValue"]["amount"] == 26.4
    if mode == "ETD":
        assert req["shipmentSpecialServices"]["etdDetail"]["requestedDocumentTypes"] == ["COMMERCIAL_INVOICE"]
        assert req["shippingDocumentSpecification"]["shippingDocumentTypes"] == ["COMMERCIAL_INVOICE"]
        assert pdf(case, doc, "invoice").content == INVOICE
    else:
        assert "shipmentSpecialServices" not in req and "shippingDocumentSpecification" not in req
        assert pdf(case, doc, "invoice").content.startswith(b"%PDF-")
    assert pdf(case, doc).content == LABEL and len(case.storage.items) == 2
    assert case.write.call_args.kwargs["fedex"] and case.write.call_args.args[3] == TRACK
    assert case.client.post(case.url, json=data).status_code == 409
    assert case.provider.call_count == 1
    with case.session() as db:
        doc = db.get(FedexDocument, doc["id"])
        assert "Sydney" not in doc.snapshot and base64.b64encode(LABEL).decode() not in doc.files
        saved = api.decrypt(doc.snapshot, doc.id)["parcel"]["items"]
        assert [i["description"] for i in saved] == [first["description"], second["description"]]
    case.user.role = "staff"
    assert case.client.get(case.url).status_code == 403


@pytest.mark.parametrize("mode", ["ETD", "MANUAL"])
@pytest.mark.parametrize("purpose", [
    "SAMPLE", "SOLD", "NOT_SOLD", "GIFT", "REPAIR_AND_RETURN", "PERSONAL_EFFECTS",
])
def test_fedex_shipment_purpose(case, mode, purpose):
    info = case.client.get(case.url.removesuffix("/documents")).json()
    assert len(info["shipment_purposes"]) == 6 and info["shipment_purposes"][purpose]
    case.provider.return_value = response(etd=mode == "ETD")
    body = case.body() | dict(invoice=mode, shipment_purpose=purpose, include_shipping=True)
    with patch.object(Canvas, "drawString", autospec=True) as draw:
        result = case.client.post(case.url, json=body).json()
        assert result["state"] == "ready" and result["has_invoice"]
        if mode == "MANUAL":
            totals = [c.args[3] for c in draw.call_args_list if c.args[3].endswith("  /  USD")]
            assert totals == [purpose.replace("_", " ") + "  /  USD"]
    customs = case.provider.call_args.args[1]["shipment"]["customsClearanceDetail"]
    assert customs["commercialInvoice"]["shipmentPurpose"] == purpose
    with case.session() as db:
        doc = db.get(FedexDocument, result["id"])
        snapshot = api.decrypt(doc.snapshot, doc.id)
        assert snapshot["shipment_purpose"] == purpose
        assert "category" not in snapshot["parcel"]


@pytest.mark.parametrize("value", ["MERCHANDISE", "OTHER", "", None])
def test_invalid_purpose_rejected_before_booking(case, value):
    body = case.body() | dict(shipment_purpose=value)
    assert case.client.post(case.url, json=body).status_code == 422
    assert case.client.get(case.url).json() == []
    case.provider.assert_not_called()
    case.write.assert_not_called()


def test_part_numbers_added_once_without_shortening_or_changing_source(case):
    a, b = case.parcel.items
    a.part = case.inv.items[0].part = "000A-01"
    a.description = "BEARING"
    b.description = "FILTER " + "X" * 63
    result = case.client.post(case.url, json=case.body()).json()
    assert result["state"] == "ready"
    expected = ["BEARING (000A-01)", b.description + " (TEST-002)"]
    assert a.description == "BEARING" and len(b.description) == 70
    case.inv.tracking = TRACK
    case.provider.return_value = response(NEXT)
    retry = case.body() | dict(reissue_of=result["id"], confirm_reissue=True)
    retry["parcel"]["items"][0]["description"] = expected[0]
    assert case.client.post(case.url, json=retry).json()["state"] == "ready"
    for call in case.provider.call_args_list:
        rows = call.args[1]["shipment"]["customsClearanceDetail"]["commodities"]
        assert [row["description"] for row in rows] == expected


@pytest.mark.parametrize(("rates", "expected"), [
    ([
        {"rateType": "PAYOR_LIST_PACKAGE", "totalNetCharge": 99, "currency": "USD"},
        {"rateType": "PAYOR_ACCOUNT_PACKAGE", "totalNetCharge": 65400, "currency": "KRW"},
    ], {"KRW": "65400"}),
    ([{"rateType": "PAYOR_ACCOUNT_PACKAGE", "totalNetCharge": {"amount": 43.21, "currency": "USD"}}],
     {"USD": "43.21"}),
    ([{"rateType": "PAYOR_LIST_PACKAGE", "totalNetCharge": 99, "currency": "USD"}], {}),
    ([{"totalNetCharge": "NaN", "currency": "KRW"}], {}),
    ([{"totalNetCharge": 55}], {}),
    ([None], {}),
    (None, {}),
])
def test_carrier_charge_optional_and_independent_of_invoice(case, rates, expected):
    transaction = case.provider.return_value["output"]["transactionShipments"][0]
    transaction["completedShipmentDetail"] = {"shipmentRating": {
        "actualRateType": "PAYOR_ACCOUNT_PACKAGE", "shipmentRateDetails": rates,
    }}
    doc = case.client.post(case.url, json=case.body()).json()
    assert doc["tracking"] == TRACK and doc["state"] == "ready"
    assert case.provider.call_count == 1 and pdf(case, doc).content == LABEL
    with case.session() as db:
        saved = api.decrypt(db.get(FedexDocument, doc["id"]).snapshot, doc["id"])
        assert saved.get("carrier_charge", {}) == expected


def test_single_piece_charge_needs_currency_and_a_positive_amount():
    piece = {"netChargeAmount": 33.25}
    transaction = {"pieceResponses": [piece]}
    assert shipment.shipment_charge(transaction) == {}
    piece["currency"] = "USD"
    assert shipment.shipment_charge(transaction) == {"USD": "33.25"}
    piece["netChargeAmount"] = 0
    assert shipment.shipment_charge(transaction) == {}


def test_reissue_only_after_confirmation(case):
    a = case.client.post(case.url, json=case.body()).json()
    case.inv.tracking = TRACK
    retry = case.body() | dict(reissue_of=a["id"], shipment_purpose="SOLD", packaging_type="FEDEX_BOX")
    retry["parcel"]["gross"] = 1730
    assert case.client.post(case.url, json=retry).status_code == 422
    retry["confirm_reissue"] = True
    case.provider.return_value = {"rejected": "BAD.ADDRESS"}
    assert case.client.post(case.url, json=retry).json()["state"] == "rejected"
    assert case.client.get(case.url).json()[-1]["state"] == "ready"
    case.provider.return_value = response(NEXT)
    b = case.client.post(case.url, json=retry).json()
    assert b["previous_id"] == a["id"] and b["tracking"] == NEXT
    spec = case.provider.call_args.args[1]["shipment"]["labelSpecification"]
    assert spec["labelStockType"] == "PAPER_85X11_TOP_HALF_LABEL"
    assert case.write.call_args.args[3:] == (NEXT, TRACK)
    assert case.write.call_args.kwargs["package"]["weight_kg"] == 1.73
    assert case.write.call_args.kwargs["package"]["fedex_package_type"] == "FEDEX_BOX"
    assert case.client.post(case.url, json=retry).status_code == 409
    assert case.provider.call_count == 3 and all(c.args[0] == "fedex-ship" for c in case.provider.call_args_list)
    assert [c.args[1]["shipment"]["customsClearanceDetail"]["commercialInvoice"]["shipmentPurpose"]
            for c in case.provider.call_args_list] == ["SAMPLE", "SOLD", "SOLD"]
    with case.session.begin() as db:
        doc = db.get(FedexDocument, a["id"])
        db.add(ShipmentStatus(document_id=doc.id, tracking=TRACK, invoice_id=doc.invoice_id,
                              status="in_transit"))
    history = case.client.get(case.url).json()
    assert [r["state"] for r in history] == ["ready", "rejected", "cancelled"]
    assert history[0]["delivery"]["status"] == "pending"
    assert history[0]["delivery"]["document_id"] == b["id"]
    assert history[1]["delivery"] is None
    assert history[2]["delivery"]["status"] == "in_transit"
    assert pdf(case, a).content == LABEL and "CANCELLED" in pdf(case, a).headers["content-disposition"]
    assert len(case.storage.items) == 4


def test_ambiguous_booking_and_broken_pdf(case):
    data = case.body()
    case.provider.side_effect = HTTPException(503)
    assert case.client.post(case.url, json=data).json()["state"] == "uncertain"
    assert case.client.post(case.url, json=data).status_code == 409
    case.provider.assert_called_once()
    case.write.assert_not_called()


def test_no_label_on_reissue_keeps_original(case):
    old = case.client.post(case.url, json=case.body()).json()
    case.inv.tracking = TRACK
    payload = response(NEXT)
    payload["output"]["transactionShipments"][0]["pieceResponses"][0]["packageDocuments"] = []
    case.provider.return_value = payload
    body = case.body() | dict(reissue_of=old["id"], confirm_reissue=True)
    result = case.client.post(case.url, json=body).json()
    assert result["tracking"] == NEXT and result["state"] == "uncertain"
    assert case.client.get(case.url).json()[-1]["state"] == "ready"
    assert case.client.post(case.url, json=body).status_code == 409


def test_validation_and_conflict(case):
    for key in ["duties", "invoice", "confirm", "service"]:
        b = case.body()
        del b[key]
        assert case.client.post(case.url, json=b).status_code == 422
    for key, value in [("hs", "12"), ("origin", "DE"), ("grams", 0), ("cents", 0), ("qty", 3)]:
        b = case.body()
        b["parcel"]["items"][0][key] = value
        assert case.client.post(case.url, json=b).status_code == (422 if key in {"hs", "grams"} else 409)
    changed = case.body()
    changed["parcel"]["gross"] += 1
    assert case.client.post(case.url, json=changed).status_code == 409
    stale = case.body()
    case.inv.tracking = "OLD"
    assert case.client.post(case.url, json=stale).status_code == 409
    assert case.client.post(case.url, json=case.body()).status_code == 409
    case.provider.assert_not_called()
    case.write.return_value = "conflict"
    doc = case.client.post(case.url, json=case.body() | dict(confirm_mismatch=True)).json()
    assert doc["onec_sync"] == "conflict" and case.write.call_args.kwargs["mismatch"]


def test_recover_storage_and_tracking_without_creation(case, monkeypatch):
    case.storage.fail = True
    monkeypatch.setattr(tracking, "check_replacement", lambda *a, **k: False)
    doc = case.client.post(case.url, json=case.body()).json()
    assert doc["state"] == "saving" and doc["onec_sync"] == "pending"
    assert pdf(case, doc).content == LABEL
    case.write.assert_not_called()
    case.storage.fail = False
    url = "/api/fedex/documents/" + doc["id"]
    assert case.client.post(url + "/save").json()["state"] == "ready"
    monkeypatch.setattr(tracking, "check_replacement", lambda *a, **k: True)
    assert case.client.post(url + "/sync-tracking").json()["onec_sync"] == "synced"
    case.provider.assert_called_once()


def test_different_carrier_only_warns_and_sync_waits_for_upgrade(case, monkeypatch):
    case.inv.carrier = "EMS Premium"
    check = Mock(return_value=False)
    monkeypatch.setattr(tracking, "check_replacement", check)
    form = case.client.get(case.url.removesuffix("/documents")).json()
    assert form["carrier_mismatch"] and not form["blocked"]
    for field in ("closed", "returns"):
        setattr(case.inv, field, True)
        assert case.client.post(case.url, json=case.body()).status_code == 422
        setattr(case.inv, field, False)
    case.provider.assert_not_called()
    doc = case.client.post(case.url, json=case.body()).json()
    assert doc["state"] == "ready" and doc["onec_sync"] == "pending"
    assert check.call_args.kwargs["carrier_mismatch"] is True
    case.write.assert_not_called()
    check.return_value = True
    url = "/api/fedex/documents/" + doc["id"] + "/sync-tracking"
    assert case.client.post(url).json()["onec_sync"] == "synced"
    assert case.write.call_args.args[3] == TRACK
    case.provider.assert_called_once()


def test_onec_wire_contract():
    ident = str(uuid4())
    with patch("app.ems.tracking.httpx.Client") as http:
        post = http.return_value.__enter__.return_value.post
        post.return_value.status_code = 200
        post.return_value.json.return_value = {"id": ident, "tracking": NEXT}
        status = write_tracking(("https://example.invalid/hs/koravto", "u", "p"), ident,
                                "ORDER", NEXT, TRACK, fedex=True)
        assert status == "synced"
        assert post.call_args.kwargs["json"] == dict(id=ident, number="ORDER",
                                                    previous_tracking=TRACK, fedex_tracking=NEXT)


@pytest.mark.parametrize("mode", ["ETD", "MANUAL"])
def test_eu_line_ids_and_repeated_parts(case, mode):
    case.parcel.country = "DE"
    for line, row, kind in zip(case.parcel.items, case.inv.items, ["MOBS", "RNKR"], strict=True):
        line.part = row.part = "0000123"
        row.kind_name = kind
    info = case.client.get(case.url.removesuffix("/documents")).json()
    assert [item["mpid"] for item in info["product_ids"]] == ["0000123_MOBS", "0000123_RNKR"]
    assert info["invoice_number"] == "KRV26120300001234"
    assert case.client.post(case.url, json=case.body() | {"invoice": mode}).json()["state"] == "ready"
    req = case.provider.call_args.args[1]["shipment"]
    for row, kind in zip(req["customsClearanceDetail"]["commodities"], ["MOBS", "RNKR"], strict=True):
        sku = "0000123_" + kind
        assert row["partNumber"] == "0000123"
        assert row["description"].endswith(" (0000123)")
        assert row["regulatoryDetails"] == [{
            "regulationCode": "EU_DE_MINIMIS", "productIdType": "SKU", "productId": sku,
            "details": {"merchantProductId": sku, "nonStandardManufacturerProductId": "0000123",
                        "standardManufacturerProductId": "NO"},
        }]


def test_pid_scope_and_currency(case, monkeypatch):
    case.parcel.country = "FR"
    case.parcel.items[1].cents = 1
    case.parcel.items[0].cents = 19999
    monkeypatch.setattr(shipment.valuation, "rate", lambda _: (date.today(), Decimal(".75")))
    assert shipment.eu_pid_details(case.parcel)
    case.parcel.items[0].cents += 1
    assert not shipment.eu_pid_details(case.parcel)
    monkeypatch.setattr(shipment.valuation, "rate", lambda _: None)
    assert shipment.eu_pid_details(case.parcel)
    case.parcel.country = "GB"
    assert not shipment.eu_pid_details(case.parcel)


def test_type_and_midnight_are_checked_before_issue(case, monkeypatch):
    data = case.body()
    row = case.inv.items[0]
    row.kind_name = "RNKR"
    assert case.client.post(case.url, json=data).status_code == 409
    row.kind_name = ""
    assert case.client.post(case.url, json=case.body()).status_code == 422
    row.kind_name = "MOBS"
    monkeypatch.setattr(ems.invoices, "now", lambda: datetime(2026, 12, 3, 15, 0, tzinfo=UTC))
    assert case.client.post(case.url, json=data).status_code == 409
    info = case.client.get(case.url.removesuffix("/documents")).json()
    assert info["invoice_number"] == "KRV26120400001234"
    case.provider.assert_not_called()


def test_numeric_document_and_legacy_kind():
    assert ems.invoices.invoice_number("0000-001234", date(2026, 12, 3)) == "KRV26120300001234"
    assert ems.invoices.invoice_number("123456789", date(2026, 12, 3)) == "KRV261203123456789"
    with pytest.raises(ValueError):
        ems.invoices.invoice_number("unknown", date.today())
    row = SimpleNamespace(kind="MOBS", kind_name="", part="00000A")
    assert shipment.identifiers(row, 1)["mpid"] == "00000A_MOBS"


def test_manual_invoice_prints_all_ids_and_exporter(case, monkeypatch):
    labels = []
    draw = Canvas.drawString

    def capture(self, x, y, text, *args, **kwargs):
        labels.append(text)
        return draw(self, x, y, text, *args, **kwargs)

    monkeypatch.setattr(Canvas, "drawString", capture)
    body = case.body() | {"invoice": "MANUAL", "duties": "DAP"}
    result = case.client.post(case.url, json=body).json()
    assert result["has_invoice"] and result["state"] == "ready"
    assert labels.count(f"AWB {TRACK}") == 1
    assert "SAMPLE  /  USD" in labels
    assert all("Reference" not in label and result["reference"] not in label for label in labels)
    assert "Shipper/Exporter" in labels
    assert "Test Export Co, REG NO: 000-00-00000" in labels
    assert "TEL: +82 32 000 0000" in labels
    assert "fedex@example.com" in labels and "sender@example.com" not in labels
    assert "Incoterms   /   DAP" in labels
    assert labels.count("NO") == 2
    assert "Oil filter (TEST-001)" in labels and "Air filter (TEST-002)" in labels
    for part in ["TEST-001", "TEST-002"]:
        assert part in labels and part + "_MOBS" in labels


def test_weight_refusal_hint_in_response_and_history(case):
    code = "COMMODITYWEIGHT.GREATERTHAN.PACKAGEWEIGHT"
    case.parcel.gross = 700
    case.provider.return_value = {"rejected": code}
    rejected = case.client.post(case.url, json=case.body()).json()
    assert rejected["state"] == "rejected"
    warning = rejected["warning"]
    assert "Суммарный вес товаров превышает вес посылки" in warning
    assert "«Подогнать под общий вес»" in warning
    assert "повторите выпуск квитанции" in warning and code not in warning
    with case.session() as db:
        doc = db.get(FedexDocument, rejected["id"])
        assert doc.warning == "Заявка отклонена. Код FedEx " + code
        assert doc.slot is None
    assert case.client.get(case.url).json()[0]["warning"] == warning
    case.provider.assert_called_once()
    case.write.assert_not_called()
    retry = case.body()
    retry["parcel"]["items"][0]["grams"] = 390
    case.provider.return_value = response()
    assert case.client.post(case.url, json=retry).json()["state"] == "ready"


def test_unrelated_refusal_keeps_fedex_code(case):
    case.provider.return_value = {"rejected": "BAD.ADDRESS"}
    rejected = case.client.post(case.url, json=case.body()).json()
    assert rejected["warning"] == "Заявка отклонена. Код FedEx BAD.ADDRESS"
    assert case.client.get(case.url).json()[0]["warning"] == rejected["warning"]


@pytest.mark.parametrize("mode", ["ETD", "MANUAL"])
@pytest.mark.parametrize("fee,total", [("8.15", "50.25"), ("0.00", "42.10")])
def test_invoice_shipping_is_separate(case, mode, fee, total):
    case.inv.shipping, case.inv.amount = Decimal(fee), Decimal(total)
    case.provider.return_value = response(etd=mode == "ETD")
    with (
        patch.object(Canvas, "drawString", autospec=True) as draw,
        patch.object(Canvas, "drawRightString", autospec=True) as right,
    ):
        result = case.client.post(case.url, json=case.body() | {
            "invoice": mode, "include_shipping": True,
        }).json()
        assert result["state"] == "ready" and result["has_invoice"]
        if mode == "MANUAL":
            labels = [c.args[3] for c in draw.call_args_list + right.call_args_list]
            assert labels.count("Shipping") == labels.count("INVOICE TOTAL") == 1
            assert fee in labels and total in labels
    customs = case.provider.call_args.args[1]["shipment"]["customsClearanceDetail"]
    assert customs["commercialInvoice"]["freightCharge"] == {"amount": float(fee), "currency": "USD"}
    assert customs["totalCustomsValue"]["amount"] == 42.1
    assert [i["customsValue"]["amount"] for i in customs["commodities"]] == [26.4, 15.7]


def test_shipping_mismatch_stale_form_and_tampering(case):
    data = case.body() | {"include_shipping": True}
    assert case.client.post(case.url, json=data | {"shipping_cents": 815}).status_code == 422
    case.inv.amount = Decimal("50.24")
    assert case.client.post(case.url, json=data).status_code == 409
    updated = case.body()
    refusal = case.client.post(case.url, json=updated | {"include_shipping": True})
    assert refusal.status_code == 422 and "Расхождение 0.01 USD" in refusal.json()["detail"]
    assert "50.25" in refusal.json()["detail"] and "50.24" in refusal.json()["detail"]
    case.provider.assert_not_called()
    case.write.assert_not_called()
    assert case.client.get(case.url).json() == []
    assert case.client.post(case.url, json=updated).json()["state"] == "ready"
    customs = case.provider.call_args.args[1]["shipment"]["customsClearanceDetail"]
    assert "freightCharge" not in customs["commercialInvoice"]


@pytest.mark.parametrize("code,sides", [
    ("YOUR_PACKAGING", (40, 25, 16)),
    ("FEDEX_PAK", (40, 25, 16)),
    ("FEDEX_PAK", (0, 0, 0)),
])
def test_measured_package_from_empty_invoice_survives_retry(case, monkeypatch, code, sides):
    case.inv.fedex_package_type = "FEDEX_BOX"
    case.inv.tracking_package_write = False
    case.parcel.gross = case.parcel.length = case.parcel.width = case.parcel.height = 0
    check = Mock(return_value=False)
    monkeypatch.setattr(tracking, "check_replacement", check)
    body = case.body() | {"packaging_type": code}
    body["parcel"].update(gross=2375, length=sides[0], width=sides[1], height=sides[2])
    doc = case.client.post(case.url, json=body).json()
    assert doc["onec_sync"] == "pending" and check.call_args.kwargs["package"]
    case.write.assert_not_called()
    req = case.provider.call_args.args[1]["shipment"]
    assert req["packagingType"] == code
    line, = req["requestedPackageLineItems"]
    assert line["weight"] == {"units": "KG", "value": 2.375}
    if code == "YOUR_PACKAGING":
        assert line["dimensions"] == dict(units="CM", length=40, width=25, height=16)
    else:
        assert "dimensions" not in line
    expected = dict(weight_kg=2.375, fedex_package_type=code)
    if any(sides):
        expected.update(length=40, width=25, height=16)
    case.inv.fedex_package_type = "FEDEX_TUBE"
    case.parcel.gross = 3020
    check.return_value = True
    assert case.client.post("/api/fedex/documents/" + doc["id"] + "/sync-tracking").json()["onec_sync"] == "synced"
    assert case.write.call_args.kwargs["package"] == expected
    case.provider.assert_called_once()


def test_no_package_edits_keep_legacy_tracking_compatible(case):
    case.inv.tracking_package_write = False
    result = case.client.post(case.url, json=case.body() | {"packaging_type": "YOUR_PACKAGING"})
    assert result.json()["onec_sync"] == "synced"
    assert case.write.call_args.kwargs["package"] is None


def test_invalid_package_never_books_or_writes(case):
    for code, changes in (
        ("UNKNOWN", {}), ("", {}), ("YOUR_PACKAGING", {"length": 0}),
        ("FEDEX_PAK", {"width": 0}), ("FEDEX_PAK", {"gross": 0}),
        ("FEDEX_PAK", {"gross": 1.5}), ("YOUR_PACKAGING", {"height": 10000}),
    ):
        body = case.body() | {"packaging_type": code}
        body["parcel"].update(changes)
        assert case.client.post(case.url, json=body).status_code == 422
    case.provider.assert_not_called()
    case.write.assert_not_called()


@pytest.mark.parametrize("fedex", [False, True])
def test_tracking_needs_package_confirmation(fedex):
    ident = str(uuid4())
    track = NEXT if fedex else "EG000000019KR"
    package = dict(weight_kg=1.003, fedex_package_type="YOUR_PACKAGING", length=10, width=20, height=30)
    key = "fedex_tracking" if fedex else "tracking"
    with patch("app.ems.tracking.httpx.Client") as http:
        post = http.return_value.__enter__.return_value.post
        def submit():
            return write_tracking(("https://example.invalid/hs/koravto", "u", "p"), ident,
                                  "ORDER", track, "PREV", mismatch=True, fedex=fedex, package=package)
        post.return_value.status_code = 200
        reply = {"id": ident, "tracking": track}
        post.return_value.json.return_value = reply
        assert submit() == "pending"
        assert post.call_args.kwargs["json"] == {
            "id": ident, "number": "ORDER", key: track, "previous_tracking": "PREV",
            "confirm_mismatch": True, "package": package,
        }
        reply["package"] = package | {"weight_kg": 1.004}
        assert submit() == "pending"
        reply["package"] = package
        assert submit() == "synced"
        post.return_value.status_code = 409
        assert submit() == "conflict"
