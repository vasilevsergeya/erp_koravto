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
    assert v["value"] == "26.40;15.70"
    assert v["weight"] == "490;310"
    assert v["hs_code"] == "8421231000;8421311000"
    assert v["EM_gubun"] == "Merchandise;Merchandise"
    assert v["receiveaddr1"] == "NSW" and v["receiveaddr3"] == p.recipient.street
    assert v["premiumcd"] == "31" and v["em_ee"] == "em"
    assert v["sendermobile1"] == "82" and v["sendermobile2"] == "10"
    p.items[0].description = "a&orderno=bad"
    p.gross = 25
    p.items[1].origin = ""
    assert len(errors(p, s)) == 3
    with pytest.raises(ValueError):
        fields(p, s, "ref")


def test_premium_and_continuation(parcel):
    s, p = parcel
    p.service = "32"
    p.country = "MX"
    assert errors(p, s)
    p.tax_id = "ABCD1234567EF"
    p.items *= 15
    p.gross = p.net + 700
    assert not errors(p, s)
    assert fields(p, s, "abc")["premiumcd"] == "32"
    pdf = render(p, s, "sample", "2026-12-14", {"tracking": "PW000000001KR"})
    assert pdf.startswith(b"%PDF-") and pdf.count(b"/Type /Page\n") == 4
    p.items.append(p.items[0])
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


def test_onec_values_and_catalog_identity(parcel):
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
    with (
        patch.object(invoices, "request", return_value=inv),
        patch.object(
            invoices,
            "catalog_details",
            return_value=dict(english_name="Filter", hs_code="123456", net_weight_kg=0.105),
        ),
    ):
        _, p = invoices.load(None, inv.id)
    assert p.gross == 1234 and p.net == 210 and p.total == 1013
    assert p.items[0].hs == "123456" and not p.items[0].origin
    p.items[0].origin = "KR"
    request = fields(p, sender, "TEST")
    keys = ("boxlength", "boxwidth", "boxheight", "totweight")
    assert [request[k] for k in keys] == ["34", "21", "12", "1234"]
    with patch("reportlab.pdfgen.canvas.Canvas.drawString", autospec=True) as draw:
        render(p, sender, "TEST", "2026-01-01", {})
        printed = [call.args[3] for call in draw.call_args_list]
        assert sum("1234 g" in line and "34 x 21 x 12 cm" in line for line in printed) == 2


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
        for hs in ("8421311000", "999999"):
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
            assert (hs in message) == (hs == p.items[1].hs)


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
        del app.dependency_overrides[current_user]
        assert client.get(base + "/pdf").status_code == 401
