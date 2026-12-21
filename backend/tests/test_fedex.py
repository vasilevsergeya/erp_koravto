"""No network, carrier bookings, S3 writes or live invoices."""

import base64
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.auth import current_user
from app.core.db import get_db
from app.ems import api as ems
from app.ems.tracking import write_tracking
from app.fedex import api, tracking
from app.fedex.model import FedexDocument
from app.models import AuditEvent, User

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
    for table in (User, AuditEvent, FedexDocument):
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
    inv = SimpleNamespace(number="INV-TEST", channel="TEST", tracking="", carrier="FedEx", currency="840",
                          closed=False, returns=False)
    monkeypatch.setattr(api.invoices, "load", lambda db, ident: (inv, p))
    monkeypatch.setattr(api, "settings", lambda db: SimpleNamespace(sender=sender))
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
                           provider=provider, write=write, storage=storage, session=session, parcel=p)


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


@pytest.mark.parametrize("duties,payer", [("DDP", "SENDER"), ("DDU", "RECIPIENT")])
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
    customs = req["customsClearanceDetail"]
    assert customs["commercialInvoice"]["termsOfSale"] == duties
    assert customs["dutiesPayment"]["paymentType"] == payer
    assert req["shippingChargesPayment"]["paymentType"] == "SENDER"
    assert customs["totalCustomsValue"] == dict(currency="USD", amount=42.1)
    first, second = customs["commodities"]
    assert first["description"] == "GASKET AND CAP AND SEAL"
    assert first["partNumber"] == "TEST-001" and second["description"] == "Air filter"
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
    case.user.role = "staff"
    assert case.client.get(case.url).status_code == 403


def test_reissue_only_after_confirmation(case):
    a = case.client.post(case.url, json=case.body()).json()
    case.inv.tracking = TRACK
    retry = case.body() | dict(reissue_of=a["id"])
    assert case.client.post(case.url, json=retry).status_code == 422
    retry["confirm_reissue"] = True
    case.provider.return_value = {"rejected": "BAD.ADDRESS"}
    assert case.client.post(case.url, json=retry).json()["state"] == "rejected"
    assert case.client.get(case.url).json()[-1]["state"] == "ready"
    case.provider.return_value = response(NEXT)
    b = case.client.post(case.url, json=retry).json()
    assert b["previous_id"] == a["id"] and b["tracking"] == NEXT
    assert case.write.call_args.args[3:] == (NEXT, TRACK)
    assert case.client.post(case.url, json=retry).status_code == 409
    assert case.provider.call_count == 3 and all(c.args[0] == "fedex-ship" for c in case.provider.call_args_list)
    assert [r["state"] for r in case.client.get(case.url).json()] == ["ready", "rejected", "cancelled"]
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
