import re
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from botocore.exceptions import ClientError
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.auth import current_user
from app.core.db import get_db
from app.ems import api, invoices, koreapost
from app.ems.documents import render
from app.ems.parcel import errors, fields
from app.models import AuditEvent, EmsDocument, Setting, User


@pytest.fixture
def parcel():
    return api.example()


def test_order_reference_preserves_full_uuid_within_dev_limit():
    record_id = str(uuid4())
    ref = api.order_reference(record_id)
    assert re.fullmatch(r"ERP[A-Z2-7]{26}", ref)
    assert api.order_reference(record_id) == ref
    assert api.order_reference(record_id[:-1] + ("1" if record_id[-1] == "0" else "0")) != ref


def test_amounts_weights_and_addresses(parcel):
    s, p = parcel
    v = fields(p, s, "ref")
    assert v["value"] == "42.10"
    assert v["contents"] == "CAR PARTS" and v["number"] == "3"
    assert v["weight"] == "330" and v["totweight"] == "990"
    assert v["hs_code"] == "8708999000" and "modelno" not in v
    assert v["EM_gubun"] == "Merchandise"
    assert v["receiveaddr1"] == "NSW" and v["receiveaddr3"] == p.recipient.street
    assert v["premiumcd"] == "31" and v["em_ee"] == "em"
    assert v["sendermobile1"] == "82" and v["sendermobile2"] == "10"
    p.items[0].description = "a&orderno=bad"
    p.items[0].grams = 99999
    p.items[0].hs = "000000"
    assert fields(p, s, "ref") == v
    p.gross = 0
    p.items[1].origin = ""
    assert len(errors(p, s)) == 2
    with pytest.raises(ValueError):
        fields(p, s, "ref")


def test_premium_and_many_source_rows(parcel):
    s, p = parcel
    p.service = "32"
    p.country = "MX"
    assert errors(p, s)
    p.tax_id = "ABCD1234567EF"
    p.items *= 20
    p.gross = 10000
    assert not errors(p, s)
    assert fields(p, s, "abc")["premiumcd"] == "32"
    pdf = render(p, s, "sample", "2026-12-14", {"tracking": "PW000000001KR"})
    assert pdf.startswith(b"%PDF-") and pdf.count(b"/Type /Page\n") == 2
    assert p.declaration.qty == 60 and p.declaration.grams == 167
    assert fields(p, s, "abc")["totweight"] == "10000"
    p.items[1].origin = "DE"
    assert p.declaration.origin == ""
    assert errors(p, s)


def test_preview_prints_sales_number_and_marks_unmeasured_box(parcel):
    sender, p = parcel
    p.gross = p.width = 0
    record = SimpleNamespace(id="test", snapshot="encrypted", receipt={})
    snapshot = dict(
        number="ТЕСТ-1",
        channel="#TEST",
        sender=sender.model_dump(),
        parcel=p.model_dump(),
        reference="ERPTEST",
        stamp="2026-01-01",
    )
    with (
        patch.object(api, "decrypt", return_value=snapshot),
        patch("reportlab.pdfgen.canvas.Canvas.drawString", autospec=True) as draw,
    ):
        api.render_record(record)
        texts = [call.args[3] for call in draw.call_args_list]
        assert any("#TEST   /   ERPTEST" in text for text in texts)
        assert sum(text.count("PENDING") for text in texts) == 4
        assert errors(p, sender)
        draw.reset_mock()
        del snapshot["channel"]
        snapshot["number"] = "OLD-1"
        api.render_record(record)
        assert any("OLD-1   /   ERPTEST" in call.args[3] for call in draw.call_args_list)


def test_onec_values_and_header_weight(parcel):
    sender, p = parcel
    inv = invoices.Invoice(
        id=uuid4(),
        number="A-1",
        channel="C-2",
        date="2026-12-14",
        carrier="EMS",
        tracking="",
        closed=False,
        returns=False,
        currency="840",
        country="AU",
        weight_kg=Decimal("1.234"),
        length=34,
        width=21,
        height=12,
        recipient=p.recipient,
        items=[
            dict(
                part="A",
                kind="MOBS",
                kind_name="Mobis",
                description="Test",
                qty=2,
                amount=Decimal("10.13"),
                weight_kg=None,
                hs="",
                origin="",
            )
        ],
    )
    with patch.object(invoices, "request", return_value=inv):
        _, p = invoices.load(None, inv.id)
    assert p.gross == 1234 and p.declaration.grams == 617 and p.total == 1013
    assert p.declaration.hs == "8708999000" and not p.declaration.origin
    p.items[0].origin = "KR"
    request = fields(p, sender, "TEST")
    keys = ("boxlength", "boxwidth", "boxheight", "totweight")
    assert [request[k] for k in keys] == ["34", "21", "12", "1234"]
    with (
        patch("reportlab.pdfgen.canvas.Canvas.drawString", autospec=True) as draw,
        patch("reportlab.pdfgen.canvas.Canvas.drawRightString", autospec=True) as right,
    ):
        render(p, sender, "TEST", "2026-01-01", {})
        printed = [call.args[3] for call in draw.call_args_list + right.call_args_list]
        assert printed.count("1234 g") == 4  # Label, two receipts and tear-off stub
        assert "34 * 21 * 12" in printed
        assert printed.count("CAR PARTS") == printed.count("8708999000") == 2
        assert printed.count("617") == 2 and "Test" not in printed
        assert sum("1234 g" in line and "34 x 21 x 12 cm" in line for line in printed) == 1


def test_xml_and_only_development_endpoint(parcel):
    s, p = parcel
    creds = koreapost.Credentials(
        key="test", customer="0011223344", security="0123456789ABCDEF", approval="TEST"
    )

    def response(track):
        return httpx.Response(
            200,
            request=httpx.Request("POST", koreapost.DEV_URL),
            content=(
                "<xsync><orderno><![CDATA[ref]]></orderno><regino>" + track + "</regino></xsync>"
            ).encode(),
        )

    with patch("httpx.Client.post", return_value=response("MG000000001KR")) as post:
        assert koreapost.apply_dev(creds, p, s, "ref")["tracking"] == "MG000000001KR"
        assert post.call_args.args[0].endswith("NewDEV.ems")
        values = post.call_args.kwargs["data"]
        assert set(values) == {"key", "option", "regData"} and bytes.fromhex(values["regData"])
        assert "Sydney" not in str(values)
        post.return_value = response("EG000000001KR")
        with pytest.raises(ValueError):
            koreapost.apply_dev(creds, p, s, "ref")
        for hs in ("8708999000", "999999"):
            post.return_value = httpx.Response(
                200,
                request=httpx.Request("POST", koreapost.DEV_URL),
                content=(
                    "<xsync><error_code>ERR-223</error_code>"
                    f"<message>private HSCODE : {hs} 는 존재하지 않습니다.</message></xsync>"
                ).encode(),
            )
            with pytest.raises(koreapost.Rejection) as rejection:
                koreapost.apply_dev(creds, p, s, "ref")
            message = str(rejection.value)
            assert message.startswith("ERR-223") and "private" not in message
            assert (hs in message) == (hs == p.declaration.hs)


class S3:
    def __init__(self):
        self.items = {}
        self.blocked = True

    def put_object(self, **params):
        if self.blocked:
            raise ClientError({"Error": {"Code": "AccessDenied"}}, "PutObject")
        assert (
            params["Key"].startswith("pdf_ems/test/") and params["ContentType"] == "application/pdf"
        )
        assert params["ServerSideEncryption"] == "AES256"
        self.items[params["Key"]] = params["Body"]

    def get_object(self, **params):
        return {"Body": BytesIO(self.items[params["Key"]])}


@compiles(JSONB, "sqlite")
def json_as_text(type_, compiler, **kw):
    return "JSON"


def test_api_duplicate_storage_and_auth():
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    for table in (User, Setting, AuditEvent, EmsDocument):
        table.__table__.create(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)

    def get_session():
        with session() as db:
            yield db

    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[get_db] = get_session
    client = TestClient(app)
    assert client.get("/api/ems/documents").status_code == 401
    user = SimpleNamespace(role="manager", id=str(uuid4()))
    app.dependency_overrides[current_user] = lambda: user
    url = "/api/ems/invoices/" + str(api.DEMO)
    data = client.get(url).json()
    body = {"mode": "preview", "revision": data["revision"], "parcel": data["parcel"]}
    assert data["declaration"] == dict(
        description="CAR PARTS", hs="8708999000", qty=3, cents=4210, origin="KR", grams=330
    )
    body["parcel"]["gross"] = 100
    assert client.post(url + "/documents", json=body).status_code == 409
    body["parcel"]["gross"] = 990
    assert client.put("/api/ems/settings", json={}).status_code == 403
    assert client.post(url + "/documents", json=body | {"mode": "production"}).status_code == 422
    body["parcel"]["items"][0]["cents"] = 100
    assert client.post(url + "/documents", json=body).status_code == 409
    body["parcel"]["items"][0]["cents"] = 2640
    s3 = S3()
    with (
        patch.object(api, "s3_client", return_value=s3),
        patch.object(api, "bucket", return_value="test"),
        patch.object(koreapost, "apply_dev", return_value={"tracking": "MG000000001KR"}) as dev,
    ):
        row = client.post(url + "/documents", json=body).json()
        assert row["state"] == "saving" and row["printable"]
        base = "/api/ems/documents/" + row["id"]
        assert client.get(base + "/pdf").content.startswith(b"%PDF-")
        assert client.post(url + "/documents", json=body).json()["id"] == row["id"]
        s3.blocked = False
        assert client.post(base + "/save").json()["state"] == "ready"
        assert client.get(base + "/pdf").content == next(iter(s3.items.values()))
        with patch.object(s3, "get_object", side_effect=AssertionError):
            label = client.get(base + "/pdf?label_only=true")
            assert label.status_code == 200 and label.content.count(b"/Type /Page\n") == 1
            assert "EMS-LABEL-TEST" in label.headers["Content-Disposition"]
            assert len(s3.items) == 1
        dev.assert_not_called()
        user.role = "admin"
        credentials = {
            "key": "test",
            "security": "0123456789ABCDEF",
            "customer": "0011223344",
            "approval": "TEST",
        }
        cfg = client.put("/api/ems/settings", json={"credentials": credentials})
        assert cfg.status_code == 200 and credentials["security"] not in cfg.text
        body.update(mode="dev", confirm=True)
        with patch.object(api, "order_reference", return_value="ERP" + "A" * 32):
            dev.side_effect = koreapost.Rejection("ERR-122")
            rejected = client.post(url + "/documents", json=body).json()
            assert rejected["state"] == "rejected"
        dev.side_effect = None
        for _ in range(2):
            result = client.post(url + "/documents", json=body).json()
            assert result["tracking"] == "MG000000001KR" and result["id"] == rejected["id"]
        assert dev.call_count == 2 and len(s3.items) == 2
        ref = dev.call_args.args[-1]
        assert ref == api.order_reference(result["id"])
        with session() as db:
            doc = db.get(EmsDocument, result["id"])
            assert api.decrypt(doc.snapshot, doc.id)["reference"] == ref
            assert all(
                "Sydney" not in record.snapshot for record in db.scalars(select(EmsDocument))
            )
        dev_url = "/api/ems/documents/" + result["id"]
        originals = s3.items.copy()
        changed = api.order(None, api.DEMO)
        changed["parcel"].gross = 1480
        changed["parcel"].items[0].qty = 1
        with patch.object(api, "order", return_value=changed) as refresh:
            new = client.post(dev_url + "/regenerate").json()
            refresh.assert_called_once()
            assert refresh.call_args.args[1] == api.DEMO
        assert new["id"] != result["id"] and new["mode"] == "preview"
        assert not new["tracking"] and new["state"] == "ready"
        assert dev.call_count == 2 and len(s3.items) == 3
        assert all(s3.items[k] == old for k, old in originals.items())
        with session() as db:
            before = db.get(EmsDocument, result["id"])
            assert before.receipt["tracking"] == "MG000000001KR"
            saved = db.get(EmsDocument, new["id"])
            decoded = api.decrypt(saved.snapshot, saved.id)
            assert decoded["regenerated_from"] == result["id"]
            assert api.Parcel.model_validate(decoded["parcel"]).declaration.grams == 740
        assert (
            client.get("/api/ems/documents/" + new["id"] + "/pdf?label_only=true").status_code
            == 200
        )
        assert client.post("/api/ems/documents/" + str(uuid4()) + "/regenerate").status_code == 409
        del app.dependency_overrides[current_user]
        assert client.post(dev_url + "/regenerate").status_code == 401
        assert client.get(base + "/pdf").status_code == 401
        assert client.get(base + "/pdf?label_only=true").status_code == 401


@pytest.mark.parametrize("track", ["", "MG000000001KR", "PW000000001KR"])
def test_a4_form_receipts_barcodes_and_preview(parcel, track):
    sender, p = parcel
    p.service = "32" if track.startswith("PW") else "31"
    receipt = {"tracking": track, "fee": "44000", "office": "TEST OFFICE"} if track else {}
    p.gross = 799
    with (
        patch("reportlab.pdfgen.canvas.Canvas.drawString", autospec=True) as draw,
        patch("app.ems.label.Code128", autospec=True) as barcode,
    ):
        barcode.return_value.width = 150
        pdf = render(p, sender, "DEMO", "2026-01-01 11:52", receipt, label_only=True)
    assert pdf.count(b"/Type /Page\n") == 1
    strings = [call.args[3] for call in draw.call_args_list]
    assert strings.count("영수증") == 2 and "CN23" in strings
    assert strings.count("TEST") == 3 and any("NOT VALID FOR POSTING" in t for t in strings)
    assert strings.count(p.recipient.name) == 4
    assert "CHECK WEIGHT" not in " ".join(strings)
    assert strings.count("CAR PARTS") == 1 and "8708999000" in strings
    assert "266" in strings and "42.10" in strings and "3" in strings
    assert "1064 g" in strings
    if track:
        assert strings.count(track) == 4 and strings.count("44,000 원") == 3
        assert barcode.call_count == 4 and barcode.return_value.drawOn.call_count == 4
        assert all(call.args[0] == track for call in barcode.call_args_list)
    else:
        barcode.assert_not_called()
        assert "PREVIEW" in strings and "44,000 원" not in strings


@pytest.mark.parametrize(
    "grams,qty,expected", [(1480, 2, 740), (1481, 2, 741), (1000, 3, 333), (0, 3, 0)]
)
def test_header_only_rounding(parcel, grams, qty, expected):
    sender, p = parcel
    p.gross = grams
    p.items[0].qty = qty - 1
    assert p.declaration.qty == qty
    assert p.declaration.grams == expected
    if grams:
        assert fields(p, sender, "test")["weight"] == str(expected)
    else:
        with pytest.raises(ValueError):
            fields(p, sender, "test")
    p.items = []
    assert p.declaration.grams == 0 and errors(p, sender)
