import re
import sqlite3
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
from pydantic import ValidationError
from reportlab.lib.units import mm
from sqlalchemy import create_engine, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.auth import current_user
from app.core.db import get_db
from app.ems import api, invoices, koreapost, money, tracking
from app.ems.documents import render
from app.ems.parcel import ShippingOptions, errors, fields, shipping_description
from app.models import AuditEvent, EmsDocument, Setting, User
from app.services.delivery import ShipmentStatus


@pytest.fixture
def parcel():
    return api.example()


def test_exporter_contact_precedence_and_missing_profile(parcel, monkeypatch):
    sender, _ = parcel
    profile = sender.model_dump() | dict(name="Test Export Co", registration="000-00-00000",
                                         email="profile@example.com", mobile="+82 10 1234 0000",
                                         region="Test City")
    monkeypatch.setattr(api, "direct_secret", lambda db, key: profile)
    actual = api.exporter(None, postal_defaults=sender)
    assert actual.model_dump() == profile | {"email": sender.email}
    assert api.exporter(None).model_dump() == profile
    empty = sender.model_copy(update={"email": ""})
    assert api.exporter(None, postal_defaults=empty).email == profile["email"]
    profile.update(region="", mobile="", email="")
    monkeypatch.setattr(api, "settings", lambda db: api.Settings(sender=sender))
    assert api.exporter(None).email == sender.email
    backup = api.exporter(None, postal_defaults=sender)
    assert (backup.email, backup.region, backup.mobile) == (sender.email, sender.region, sender.mobile)
    assert backup.phone == profile["phone"]
    profile.clear()
    with pytest.raises(api.HTTPException) as unavailable:
        api.exporter(None, postal_defaults=sender)
    assert unavailable.value.status_code == 503


@pytest.mark.parametrize("shipping, per_page", [(None, 9), (815, 8)])
def test_commercial_invoice_pages_and_postal_data(parcel, shipping, per_page):
    s, p = parcel
    sender = api.Exporter(**s.model_dump(), registration="TEST-123")
    p.items = [p.items[0].model_copy(update={"part": f"Part-{i}"}) for i in range(30)]
    p.category = "Merchandise"
    track = "EG000000019KR"
    with (
        patch("reportlab.pdfgen.canvas.Canvas.drawString", autospec=True) as draw,
        patch("reportlab.pdfgen.canvas.Canvas.drawRightString", autospec=True) as right,
    ):
        render(p, sender, "01 / ERPREF", "2026-01-02 12:00", {"tracking": track, "prcpaymethcd": "12"},
               production=True, invoice_number="KRV26010200000001", shipping_cents=shipping)
    labels = [c.args[3] for c in draw.call_args_list]
    text = " ".join(labels)
    assert "MOB: " + s.mobile in text and "REG NO: TEST-123" in text
    assert "Reference" not in text and "Incoterms" not in text
    assert labels.count("COMMERCIAL INVOICE") == labels.count("AWB " + track) == 4
    assert labels.count("MERCHANDISE  /  USD") == 4
    assert labels.count("Shipping") == labels.count("INVOICE TOTAL") == int(shipping is not None)
    assert labels.count("PAGE SUBTOTAL") == 3 and labels.count("TOTAL   /   ALL GOODS") == 1
    assert labels.count("M-PID  /  Merchant SKU") == 30
    assert labels.count("S-PID  /  Standard") == 30
    assert labels.count("NS-PID  /  Manufacturer part number") == 30
    assert [v for v in labels if v.startswith("Part-")] == [i.part for i in p.items for _ in range(2)]
    assert labels.index(f"Part-{per_page-1}") < labels.index("PAGE SUBTOTAL") < labels.index(f"Part-{per_page}")
    assert sum("Invoice No. KRV26010200000001" in c.args[3] for c in right.call_args_list) == 4


@pytest.mark.parametrize("service,track", [("31", "EG000000019KR"), ("32", "UP000000019KR")])
@pytest.mark.parametrize("shipping", [None, 815])
def test_standalone_invoice_preserves_every_invoice_page(parcel, service, track, shipping):
    s, p = parcel
    p.service = service
    p.items = [p.items[0].model_copy(update={"part": f"Part-{i}"}) for i in range(18)]
    sender = api.Exporter(**s.model_dump(), registration="TEST-123")
    receipt = {"tracking": track, "prcpaymethcd": "12", "fee": "44000"}

    def printed(invoice_only):
        with (
            patch("reportlab.pdfgen.canvas.Canvas.drawString", autospec=True) as draw,
            patch("reportlab.pdfgen.canvas.Canvas.drawRightString", autospec=True) as right,
        ):
            pdf = render(p, sender, "DEMO", "2026-01-02", receipt, invoice_only=invoice_only,
                         production=True, invoice_number="KRV26010200000001", shipping_cents=shipping)
        return pdf, [c.args[3] for c in draw.call_args_list], [c.args[3] for c in right.call_args_list]

    bundle, full, full_right = printed(False)
    invoice, labels, right = printed(True)
    pages = 3 if shipping is not None else 2
    assert bundle.count(b"/Type /Page\n") == pages + 1
    assert invoice.count(b"/Type /Page\n") == pages
    assert b"/Subtype /Link" not in invoice and "CN23" not in labels
    assert labels == full[full.index("COMMERCIAL INVOICE"):] and full_right == right
    assert labels.count("AWB " + track) == pages
    assert labels.count("INVOICE TOTAL") == int(shipping is not None)
    assert [t for t in labels if t.startswith("Part-")] == [i.part for i in p.items for _ in range(2)]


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
    assert v["contents"] == "Oil filter;Air filter" and v["number"] == "2;1"
    assert v["weight"] == "490;310" and v["totweight"] == "990"
    assert v["hs_code"] == "8421231000;8421311000" and v["modelno"] == "TEST-001;TEST-002"
    assert v["mpid"] == v["nspid"] == "TEST-001;TEST-002"
    assert v["spid"] == "NA;NA"
    assert v["EM_gubun"] == "Sample;Sample" and v["origin"] == "KR;KR"
    assert v["xprtnoyn"] == "N" and "xprtno1" not in v
    assert v["receiveaddr1"] == "NSW" and v["receiveaddr3"] == p.recipient.street
    assert v["premiumcd"] == "31" and v["em_ee"] == "em"
    assert v["sendermobile1"] == "82" and v["sendermobile2"] == "10"
    for field, value in [("description", "A&orderno=bad"), ("part", "A;B"), ("hs", "12;3456"),
                         ("origin", "??"), ("grams", 0), ("description", "X" * 71)]:
        invalid = p.model_copy(deep=True)
        setattr(invalid.items[0], field, value)
        with pytest.raises(ValueError):
            fields(invalid, s, "ref")
    p.gross = 0
    p.items[1].origin = ""
    assert len(errors(p, s)) == 2
    with pytest.raises(ValueError):
        fields(p, s, "ref")


@pytest.mark.parametrize("service", ["31", "32"])
@pytest.mark.parametrize("hs_code", ["012345", "84212310", "8421231000"])
def test_line_hs_code_in_request_cn23_and_invoice(parcel, service, hs_code):
    sender, p = parcel
    p.service = service
    p.items[0].hs = hs_code
    assert fields(p, sender, "ref")["hs_code"] == hs_code + ";8421311000"
    with (
        patch("reportlab.pdfgen.canvas.Canvas.drawString", autospec=True) as draw,
        patch("reportlab.pdfgen.canvas.Canvas.drawRightString", autospec=True) as right,
    ):
        render(p, sender, "TEST", "2026-01-01", {})
        printed = [call.args[3] for call in draw.call_args_list + right.call_args_list]
        assert printed.count(hs_code) == 2 and "8708999000" not in printed


@pytest.mark.parametrize("bad", ["", "12345", "12345678901", "123.456", "１２３４５６", "A23456"])
def test_invalid_line_hs_code(parcel, bad):
    sender, p = parcel
    p.items[1].hs = bad
    with pytest.raises(ValueError, match="Строка 2 · HS-код"):
        fields(p, sender, "abc")


@pytest.mark.parametrize("service", ["31", "32"])
@pytest.mark.parametrize("country", ["DE", "US", "AU"])
def test_product_identifiers_match_invoice_order(parcel, service, country):
    sender, p = parcel
    p.service, p.country = service, country
    parts = ["00aB-1", "XY_999", "00aB-1", "0" * 70]
    p.items = [p.items[0].model_copy(update={"part": part, "grams": 100}) for part in parts]
    payload = fields(p, sender, "ref")
    assert payload["mpid"] == payload["nspid"] == payload["modelno"] == ";".join(parts)
    assert payload["spid"] == "NA;NA;NA;NA"
    assert payload["number"] == "2;2;2;2"
    for invalid in ("", "X" * 71, "X;Y", "X&Y", "X=Y", "X\nY"):
        p.items[1].part = invalid
        with pytest.raises(ValueError, match="Строка 2 · артикул"):
            fields(p, sender, "ref")


def test_archived_invoice_without_product_ids_stays_unchanged(parcel):
    sender, p = parcel
    snapshot = dict(number="OLD", itemized=True, sender=sender.model_dump(),
                    parcel=p.model_dump(), reference="ERP", stamp="2026-12-18")
    record = SimpleNamespace(id="old", snapshot="old", receipt={})
    with (
        patch.object(api, "decrypt", return_value=snapshot),
        patch("reportlab.pdfgen.canvas.Canvas.drawString", autospec=True) as draw,
    ):
        api.render_record(record)
        printed = [c.args[3] for c in draw.call_args_list]
        assert "Description / Part number" in printed and printed.count("TEST-001") == 1
        assert not {"mpid", "nspid", "spid"}.intersection(printed)
        draw.reset_mock()
        snapshot["product_ids"] = True
        api.render_record(record)
        printed = [c.args[3] for c in draw.call_args_list]
        assert printed.count("TEST-001") == 2 and printed.count("NA") == 2


@pytest.mark.parametrize("count", [1, 4, 5, 15, 16, 30])
def test_itemized_package(parcel, count):
    s, p = parcel
    p.service = "32"
    p.country = "MX"
    assert errors(p, s)
    p.tax_id = "ABCD1234567EF"
    p.items = [p.items[i % 2].model_copy(update={
        "description": f"Part {i+1}", "hs": str(880000+i), "grams": i+100,
        "origin": "KR" if i % 2 == 0 else "DE",
    }) for i in range(count)]
    p.gross = 10000
    values = fields(p, s, "abc")
    for key in ("contents", "EM_gubun", "number", "weight", "value", "hs_code", "origin", "modelno"):
        assert len(values[key].split(";")) == count
    assert values["mpid"].split(";") == values["nspid"].split(";") == [i.part for i in p.items]
    assert values["spid"].split(";") == ["NA"] * count
    assert values["weight"].split(";") == [str(i.grams) for i in p.items]
    assert values["contents"].split(";") == [i.description for i in p.items]
    assert values["origin"].split(";") == [i.origin for i in p.items]
    assert values["hs_code"].split(";") == [i.hs for i in p.items]
    assert values["totweight"] == "10000"
    with (
        patch("reportlab.pdfgen.canvas.Canvas.drawString", autospec=True) as draw,
        patch("reportlab.pdfgen.canvas.Canvas.drawRightString", autospec=True) as right,
    ):
        pdf = render(p, s, "sample", "2026-12-14", {"tracking": "PW000000001KR"})
        printed = [call.args[3] for call in draw.call_args_list + right.call_args_list]
    assert pdf.count(b"/Type /Page\n") == 2 + int(count > 15)
    assert b"/Subtype /Link" in pdf and "See Commercial Invoice PW000000001KR" in printed
    for i, row in enumerate(p.items):
        assert printed.count(row.description) == printed.count(row.hs) == (2 if i < 4 else 1)
    for key in ("mpid", "nspid", "spid", "NA"):
        assert printed.count(key) == count
    for pos, part in zip((idx for idx, value in enumerate(printed) if value == "mpid"), p.items):
        assert printed[pos:pos+6] == ["mpid", part.part, "nspid", part.part, "spid", "NA"]
    assert printed.count("TOTAL   /   ALL GOODS") == 1
    assert printed.count("PAGE SUBTOTAL") == int(count > 15)
    assert str(p.net) in printed
    assert printed.count("COMMERCIAL INVOICE") == 1 + int(count > 15)
    p.items = [p.items[0]] * 31
    with pytest.raises(ValueError, match="30 позиций"):
        fields(p, s, "abc")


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
                weight_kg=Decimal("0.1234"),
                hs="999999",
                origin="",
            )
        ],
    )
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE articles(part_number, nomenclature_type, english_name, hs_code)")
    db.executemany("INSERT INTO articles VALUES (?,?,?,?)", [
        ("A", "MOBS", "Oil filter", "012345"), ("A", "SSYG", "Other", "777777"),
    ])
    with patch.object(invoices, "request", return_value=inv), patch.object(invoices, "connection", return_value=db):
        _, p = invoices.load(None, inv.id)
    assert p.gross == 1234 and p.net == 247 and p.total == 1013
    assert p.items[0].hs == "012345" and not p.items[0].origin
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
        assert printed.count("Test") == printed.count("012345") == 2
        assert printed.count("247") >= 2 and "999999" not in printed
        assert sum("1234 g" in line and "34 x 21 x 12 cm" in line for line in printed) == 1


@pytest.mark.parametrize("service", ["31", "32"])
@pytest.mark.parametrize("category", ["Sample", "Merchandise"])
@pytest.mark.parametrize("export", [False, True])
def test_options_in_api_cn23_and_invoice(parcel, service, category, export):
    s, p = parcel
    p.service, p.category, p.export_required = service, category, export
    if service == "31" and export:
        with pytest.raises(ValueError, match="номер экспортной"):
            fields(p, s, "ref")
        p.export_number = "AAA00000000001"
    v = fields(p, s, "ref")
    assert (v["premiumcd"], v["EM_gubun"]) == (service, category + ";" + category)
    assert "paytypecd" not in v and "prcpaymethcd" not in v
    if service == "32":
        assert v["premiumexportyn"] == ("Y" if export else "N")
        assert "xprtnoyn" not in v and "xprtno1" not in v
    else:
        assert "premiumexportyn" not in v and v["xprtnoyn"] == ("Y" if export else "N")
        if export:
            assert v["xprtno1"] == p.export_number
            assert v["totdivsendyn1"] == "Y" and v["wrapcnt1"] == "1"
            p.export_split = True
            assert fields(p, s, "ref")["totdivsendyn1"] == "N"
    with (
        patch("app.ems.label.Sheet.checkbox", autospec=True) as check,
        patch("reportlab.pdfgen.canvas.Canvas.drawString", autospec=True) as draw,
    ):
        render(p, s, "DEMO", "2026-01-01", {})
        boxes = {(c.args[1], c.args[2]): c.args[3] for c in check.call_args_list}
        assert boxes[30, 375] == (category == "Sample")
        assert boxes[131, 375] == (category == "Merchandise")
        assert boxes[210, 375] == export
        assert boxes[371, 358] and not boxes[371, 349]
        assert category.upper() + "  /  USD" in [c.args[3] for c in draw.call_args_list]


def test_bad_options_and_legacy_snapshot(parcel):
    for bad in (
        {"category": "Gift"}, {"service": "14"}, {"export_required": 1},
        {"export_number": "AAA00000000001"}, {"export_required": True, "export_number": "XXX"},
        {"prcpaymethcd": "10"}, {"export_split": True},
        {"service": "32", "export_required": True, "export_number": "AAA00000000001"},
    ):
        with pytest.raises(ValidationError):
            ShippingOptions.model_validate({"service": "31"} | bad)
    s, p = parcel
    old = p.model_dump(exclude={"category", "export_required", "export_number", "export_split", "hs_code"})
    saved = api.saved_parcel({"parcel": old})
    assert saved.category == "Merchandise"
    snapshot = dict(number="OLD", sender=s.model_dump(), parcel=old, reference="ERP", stamp="TEST")
    record = SimpleNamespace(id="test", snapshot="encrypted", receipt={})
    with (
        patch.object(api, "decrypt", return_value=snapshot),
        patch("app.ems.label.Sheet.checkbox", autospec=True) as check,
    ):
        with patch("reportlab.pdfgen.canvas.Canvas.drawString", autospec=True) as draw:
            api.render_record(record, label_only=True)
            texts = [c.args[3] for c in draw.call_args_list]
            assert "CAR PARTS" in texts and "8708999000" in texts and "330" in texts
            old["hs_code"] = "654321"
            draw.reset_mock()
            api.render_record(record)
            texts = [c.args[3] for c in draw.call_args_list]
            assert "654321" in texts and "8421231000" not in texts
            draw.reset_mock()
            with patch("reportlab.pdfgen.canvas.Canvas.drawRightString", autospec=True) as right:
                api.render_record(record, invoice_only=True)
            invoice_texts = [c.args[3] for c in draw.call_args_list + right.call_args_list]
            assert "CN23" not in invoice_texts and "COMMERCIAL INVOICE" in invoice_texts
            assert "CAR PARTS" in invoice_texts and "654321" in invoice_texts
        boxes = {(c.args[1], c.args[2]): c.args[3] for c in check.call_args_list}
        assert boxes[131, 375] and not boxes[30, 375] and not boxes[371, 358]


@pytest.mark.parametrize("payment", ["10", "", "12"])
def test_contract_preflight(parcel, payment):
    s, p = parcel
    creds = koreapost.Credentials(
        key="test", customer="0011223344", security="0123456789ABCDEF", approval="TEST"
    )
    with patch.object(koreapost, "HTTPSConnection") as https, patch("httpx.Client.post") as post:
        response = https.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = (
            "<xsync><contractInfo><apprno>OTHER</apprno><prcpaymethcd>12</prcpaymethcd>"
            "</contractInfo><contractInfo><apprno>TEST</apprno>"
            f"<prcpaymethcd>{payment}</prcpaymethcd></contractInfo></xsync>"
        ).encode()
        if payment == "12":
            koreapost.require_postpaid(creds)
        else:
            with pytest.raises(koreapost.ContractError):
                koreapost.apply_dev(creds, p, s, "ref")
        post.assert_not_called()
        method, url = https.return_value.request.call_args.args
        assert method == "GET" and url.startswith("/api.EmsPrcPayMethodList.ems?regkey=test")
        assert "TEST" not in url and "0011223344" not in url
        response.read.return_value = b"<html>not a contract</html>"
        with pytest.raises(koreapost.ContractError):
            koreapost.apply_dev(creds, p, s, "ref")
        post.assert_not_called()


def test_xml_and_only_development_endpoint(parcel):
    s, p = parcel
    creds = koreapost.Credentials(
        key="test", customer="0011223344", security="0123456789ABCDEF", approval="TEST"
    )

    def response(track, payment="12"):
        return httpx.Response(
            200,
            request=httpx.Request("POST", koreapost.DEV_URL),
            content=(
                f"<xsync><orderno><![CDATA[ref]]></orderno><regino>{track}</regino>"
                f"<prcpaymethcd>{payment}</prcpaymethcd></xsync>"
            ).encode(),
        )

    with (
        patch.object(koreapost, "require_postpaid") as verify,
        patch("httpx.Client.post", return_value=response("MG000000001KR")) as post,
    ):
        assert koreapost.apply_dev(creds, p, s, "ref")["tracking"] == "MG000000001KR"
        verify.assert_called_once_with(creds)
        assert post.call_args.args[0].endswith("NewDEV.ems")
        values = post.call_args.kwargs["data"]
        assert set(values) == {"key", "option", "regData"} and bytes.fromhex(values["regData"])
        assert "Sydney" not in str(values)
        expected = fields(p, s, "ref")
        expected.update(mpid="TEST-001;TEST-002", nspid="TEST-001;TEST-002", spid="NA;NA")
        assert values["regData"] == koreapost.encrypt_request(creds, expected)
        for payment in ("10", ""):
            post.return_value = response("MG000000001KR", payment)
            with pytest.raises(koreapost.PaymentMismatch):
                koreapost.apply_dev(creds, p, s, "ref")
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
            params["Key"].startswith(("pdf_ems/test/", "pdf_ems/production/")) and params["ContentType"] == "application/pdf"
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
    for table in (User, Setting, AuditEvent, EmsDocument, ShipmentStatus):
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
    assert [i["grams"] for i in data["parcel"]["items"]] == [490, 310]
    assert "hs_code" not in data["parcel"]
    for field, value in [("qty", 3), ("origin", "DE"), ("part", "CHANGED")]:
        items = body["parcel"]["items"].copy()
        items[0] = items[0] | {field: value}
        bad = body | {"parcel": body["parcel"] | {"items": items}}
        assert client.post(url + "/documents", json=bad).status_code == 409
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
            invoice = client.get(base + "/invoice.pdf")
            assert invoice.status_code == 200 and invoice.content.count(b"/Type /Page\n") == 1
            assert "EMS-INVOICE-TEST" in invoice.headers["Content-Disposition"]
            assert invoice.headers["content-type"] == "application/pdf"
            assert invoice.headers["Cache-Control"] == "private, no-store"
            label = client.get(base + "/pdf?label_only=true")
            assert label.status_code == 200 and label.content.count(b"/Type /Page\n") == 1
            assert "EMS-LABEL-NO-POSTAGE-TEST" in label.headers["Content-Disposition"]
            small = client.get(base + "/pdf?label_only=true&label_format=label_printer")
            assert small.status_code == 200 and small.content.count(b"/Type /Page\n") == 1
            assert "EMS-LABEL-PRINTER-NO-POSTAGE-TEST" in small.headers["Content-Disposition"]
            strip = client.get(base + "/pdf?label_only=true&label_format=small_label")
            assert strip.status_code == 200 and strip.content.count(b"/Type /Page\n") == 1
            assert "EMS-SMALL-LABEL-NO-POSTAGE-TEST" in strip.headers["Content-Disposition"]
            assert strip.headers["Cache-Control"] == "private, no-store"
            assert client.get(base + "/pdf?label_format=small_label").status_code == 422
            assert client.get(base + "/pdf?label_only=true&label_format=unknown").status_code == 422
            assert client.get(base + "/pdf?label_format=label_printer").status_code == 422
            assert client.get(base + "/pdf?hide_postage=true").status_code == 422
            # A pre-upgrade receipt still has only its original label and invoice.
            with session.begin() as db:
                db.get(EmsDocument, row["id"]).receipt = {}
            assert not client.get("/api/ems/documents").json()[0]["has_postage_free_label"]
            assert client.get(base + "/invoice.pdf").status_code == 200
            for fmt in ("a4", "label_printer", "small_label"):
                path = base + "/pdf?label_only=true&label_format=" + fmt
                assert "NO-POSTAGE" not in client.get(path).headers["Content-Disposition"]
                assert client.get(path + "&hide_postage=true").status_code == 404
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
        assert rejected["error_code"] == "ERR-122" and result["error_code"] is None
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
            options = ShippingOptions(service="32", category="Merchandise", export_required=True)
            new = client.post(dev_url + "/regenerate", json=options.model_dump()).json()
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
            assert api.saved_parcel(decoded).options() == options.model_dump()
            assert decoded["itemized"] and decoded["product_ids"] and api.saved_parcel(decoded).net == 800
        assert client.get("/api/ems/documents").json()[0]["options"] == options.model_dump()
        body["parcel"].update(options.model_dump())
        assert client.post(url + "/documents", json=body | {"confirm": False}).status_code == 422
        body["parcel"]["recipient"]["city"] = "Changed"
        assert client.post(url + "/documents", json=body).status_code == 422
        body["parcel"]["recipient"]["city"] = "Sydney"
        dev.side_effect = koreapost.ContractError("TEST")
        denied = client.post(url + "/documents", json=body).json()
        assert denied["state"] == "rejected" and not denied["printable"]
        assert dev.call_args.args[1].options() == options.model_dump()
        dev.side_effect = koreapost.PaymentMismatch()
        mismatch = client.post(url + "/documents", json=body).json()
        assert mismatch["state"] == "uncertain" and not mismatch["printable"]
        assert client.post(url + "/documents", json=body).json()["id"] == mismatch["id"]
        assert dev.call_count == 4
        assert (
            client.get("/api/ems/documents/" + new["id"] + "/pdf?label_only=true").status_code
            == 200
        )
        assert client.post("/api/ems/documents/" + str(uuid4()) + "/regenerate").status_code == 409
        del app.dependency_overrides[current_user]
        assert client.post(dev_url + "/regenerate").status_code == 401
        assert client.get(base + "/pdf").status_code == 401
        assert client.get(base + "/invoice.pdf").status_code == 401
        assert client.get(base + "/pdf?label_only=true").status_code == 401
        assert client.get(base + "/pdf?label_only=true&label_format=label_printer").status_code == 401
        assert client.get(base + "/pdf?label_only=true&label_format=small_label").status_code == 401


@pytest.mark.parametrize("service,track", [
    ("31", "EG000000001KR"), ("32", "UP000000001KR"),
    ("31", "MG000000001KR"), ("32", "PW000000001KR"), ("31", ""),
])
def test_label_printer_page_and_cn23(parcel, service, track):
    sender, p = parcel
    p.service = service
    p.items *= 3
    production = track.startswith(("EG", "UP"))
    receipt = {"tracking": track, "fee": "44000", "prcpaymethcd": "12"}
    with (
        patch("reportlab.pdfgen.canvas.Canvas.drawString", autospec=True) as draw,
        patch("app.ems.label.Code128", autospec=True) as barcode,
    ):
        barcode.return_value.width = 78 * mm
        pdf = render(p, sender, "DEMO", "2026-01-01 11:52", receipt, production=production,
                     label_only=True, label_format="label_printer")
    assert pdf.count(b"/Type /Page\n") == 1
    box = re.search(rb"/MediaBox\s*\[\s*0 0 ([\d.]+) ([\d.]+)\s*\]", pdf)
    assert box and [float(n) / mm for n in box.groups()] == pytest.approx([101.6, 152.4])
    strings = [call.args[3] for call in draw.call_args_list]
    assert ("EMS Premium" if service == "32" else "EMS") in strings
    assert sender.name in strings and p.recipient.name in strings and p.recipient.postal in strings
    assert "CN23" in strings and strings.count("8421231000") == strings.count("8421311000") == 2
    assert "TOTAL   9 pcs   /   USD 126.30" in strings and "Gross   990 g" in strings
    assert "영수증" not in strings and "COMMERCIAL INVOICE" not in strings
    assert ("NOT VALID FOR POSTING" in strings) == ("TEST" in strings) == (not production)
    if track:
        assert strings.count(track) == 1 and f"See Commercial Invoice {track}   /   6 lines" in strings
        assert barcode.call_count == 1 and barcode.call_args.args[0] == track
    else:
        assert "PREVIEW" in strings
        barcode.assert_not_called()
    if production:
        with pytest.raises(ValueError, match="Unconfirmed"):
            render(p, sender, "ref", "2026-01-01", receipt | {"prcpaymethcd": "10"},
                   production=True, label_only=True, label_format="label_printer")


@pytest.mark.parametrize("track", ["", "MG000000001KR", "PW000000001KR"])
@pytest.mark.parametrize("label_format,size", [("a4", (210, 297)), ("small_label", (107.1, 271.2))])
def test_form_receipts_barcodes_and_preview(parcel, track, label_format, size):
    sender, p = parcel
    p.service = "32" if track.startswith("PW") else "31"
    receipt = {"tracking": track, "fee": "44000", "office": "TEST OFFICE"} if track else {}
    p.gross = 799
    with (
        patch("reportlab.pdfgen.canvas.Canvas.drawString", autospec=True) as draw,
        patch("app.ems.label.Code128", autospec=True) as barcode,
    ):
        barcode.return_value.width = 150
        options = {} if label_format == "a4" else {"label_format": label_format}
        pdf = render(p, sender, "DEMO", "2026-01-01 11:52", receipt, label_only=True, **options)
    assert pdf.count(b"/Type /Page\n") == 1
    box = re.search(rb"/MediaBox\s*\[\s*0 0 ([\d.]+) ([\d.]+)\s*\]", pdf)
    assert box and [float(n) / mm for n in box.groups()] == pytest.approx(size)
    strings = [call.args[3] for call in draw.call_args_list]
    assert strings.count("영수증") == 2 and "CN23" in strings
    assert strings.count("TEST") == 3 and any("NOT VALID FOR POSTING" in t for t in strings)
    assert strings.count(p.recipient.name) == 4
    assert "CHECK WEIGHT" not in " ".join(strings)
    assert "Oil filter" in strings and "8421311000" in strings and "CAR PARTS" not in strings
    assert "490" in strings and "310" in strings and any("3 pcs  /  USD 42.10" in v for v in strings)
    assert "1064 g" in strings
    if track:
        assert strings.count(track) == 4
        # A4 omits the thousands separator on the narrow stub.
        assert strings.count("44,000 원") == (3 if label_format == "a4" else 4)
        assert sum(t.replace(",", "") == "44000 원" for t in strings) == 4
        assert barcode.call_count == 4 and barcode.return_value.drawOn.call_count == 4
        assert all(call.args[0] == track for call in barcode.call_args_list)
    else:
        barcode.assert_not_called()
        assert "PREVIEW" in strings and "44,000 원" not in strings


@pytest.mark.parametrize("service,track", [("31", "EG000000019KR"), ("32", "UP000000019KR")])
@pytest.mark.parametrize("paper,copies", [("a4", 4), ("small_label", 4), ("label_printer", 1)])
def test_postage_free_label_blanks_main_field_and_keeps_both_slip_amounts(parcel, service, track, paper, copies):
    sender, p = parcel
    p.service = service
    receipt = {"tracking": track, "fee": "44000", "prcpaymethcd": "12"}

    def printed(**options):
        with patch("reportlab.pdfgen.canvas.Canvas.drawString", autospec=True) as draw:
            pdf = render(p, sender, "DEMO", "2026-01-01 11:52", receipt, production=True,
                         label_only=True, label_format=paper, **options)
        assert pdf.count(b"/Type /Page\n") == 1
        return [call.args[3] for call in draw.call_args_list]

    hidden = printed(hide_postage=True)
    original = printed()
    assert receipt["fee"] == "44000"
    assert hidden.count(track) == copies and "CN23" in hidden
    assert sum("44000" in s.replace(",", "") for s in original) == copies
    if paper == "label_printer":
        assert hidden == [s for s in original if s != "Postage   44,000 원"]
    else:
        index = original.index("Postage")
        assert original[index:index+3] == ["Postage", "우편요금", "44,000 원"]
        expected = original[:index] + original[index+3:]
        # The stub follows both receipts. Only its amount remains hidden.
        del expected[max(i for i, value in enumerate(expected) if value in ("44,000 원", "44000 원"))]
        assert hidden == expected
        assert hidden.count("우편요금") == 2 and hidden.count("Postage") == 1
        assert [hidden[i+1] for i, value in enumerate(hidden) if value == "우편요금"] == ["44,000 원"] * 2


def test_small_label_perforations_and_legacy_snapshot(parcel):
    sender, p = parcel
    receipt = {"tracking": "MG000000001KR"}
    frames = []

    def frame(canvas, x, y, width, height, *args, **kwargs):
        # Paper coordinates from the leading edge, after rotation and translation.
        points = [canvas.absolutePosition(x, y), canvas.absolutePosition(x + width, y + height)]
        if width > 50 * mm and height > 20 * mm:
            xs, ys = zip(*points)
            frames.append((271.2 - max(ys) / mm, 271.2 - min(ys) / mm,
                           min(xs) / mm, max(xs) / mm))

    with (
        patch("reportlab.pdfgen.canvas.Canvas.rect", new=frame),
        patch("reportlab.pdfgen.canvas.Canvas.drawString", autospec=True) as draw,
    ):
        render(p, sender, "DEMO", "2026-01-01", receipt, label_only=True,
               label_format="small_label", legacy_hs="8708999000")
    assert frames[0] == pytest.approx((2.8, 161.4, 39.6, 85.85), abs=0.01)
    assert frames[-2] == pytest.approx((165.8, 239, 53.45, 102.85), abs=0.01)
    assert frames[-1] == pytest.approx((165.8, 239, 2.85, 52.25), abs=0.01)
    strings = [call.args[3] for call in draw.call_args_list]
    assert "CAR PARTS" in strings and "8708999000" in strings
    with pytest.raises(ValueError, match="standalone"):
        render(p, sender, "DEMO", "2026-01-01", receipt, label_format="small_label")


@pytest.mark.parametrize(("raw", "expected"), [
    ("Piston&Pin & Ring", "Piston AND Pin AND Ring"),
    ("Filter &amp; Seal", "Filter AND Seal"),
    ('Clip "A"\\B: [L] – 2×3', "Clip A /B (L) - 2 X 3"),
    ("Set+Cap; Qty=2", "Set PLUS Cap, Qty EQUALS 2"),
    ("Filter\t#1\n50%", "Filter 1 50 PERCENT"),
    ("Seal  (A-1/B), 3.2", "Seal  (A-1/B), 3.2"),
])
def test_shipping_description_at_invoice_load(parcel, raw, expected):
    sender, p = parcel
    row = invoices.Row(part="A-1", kind="MOBS", kind_name="", hs="", qty=1,
                       origin="KR", weight_kg="0.1", amount=10, description=raw)
    hit = dict(nomenclature_type="MOBS", english_name="Other", hs_code="012345")
    line = invoices.invoice_line(row, {"A-1": [hit]})
    assert line.description == shipping_description(expected) == expected
    assert row.description == raw
    row.description = "Деталь"
    hit["english_name"] = raw
    assert invoices.invoice_line(row, {"A-1": [hit]}) == line
    p.items[0] = line
    for service in ("31", "32"):
        p.service = service
        data = fields(p, sender, "ref")
        assert data["contents"] == expected + ";Air filter"
        assert data["mpid"] == "A-1;TEST-002"


def test_expanded_description_does_not_break_invoice_load():
    raw = "Clip" + "+" * 60
    row = invoices.Row(part="A", kind="", kind_name="", hs="", qty=1,
                       origin="KR", weight_kg="0.1", amount=10, description=raw)
    assert invoices.invoice_line(row, {}).description == raw


def test_catalog_no_cross_type_or_onec_fallback():
    row = invoices.Row(part="a", kind="RNKR", kind_name="", hs="123456", qty=4,
                       origin="kr", weight_kg=None, amount=20, description="Фильтр")
    hit = dict(nomenclature_type="RENAULT", english_name="Filter", hs_code="012345")
    matched = invoices.invoice_line(row, {"A": [hit]})
    assert matched.description == "Filter" and matched.hs == "012345" and matched.grams == 0
    for data in ({}, {"A": [hit, hit]}, {"A": [hit | {"nomenclature_type": "MOBS"}]},
                 {"A": [hit | {"hs_code": "bad"}]}):
        assert invoices.invoice_line(row, data).hs == ""
    with patch.object(invoices, "connection", side_effect=sqlite3.OperationalError):
        assert invoices.catalog_rows([row]) == {}


@pytest.mark.parametrize("service", ["31", "32"])
@pytest.mark.parametrize("gross", [799, 800, 990])
def test_known_weights_sent_unchanged(parcel, service, gross):
    s, p = parcel
    p.service, p.gross = service, gross
    data = fields(p, s, "abc")
    assert data["totweight"] == str(gross)
    assert data["weight"] == "490;310"


@pytest.mark.parametrize("service", ["31", "32"])
def test_corrected_line_weights(parcel, service):
    sender, original = parcel
    p = original.model_copy(deep=True)
    p.service = service
    p.items[0].grams = 680
    invoices.check_lines(p, original)
    data = fields(p, sender, "abc")
    assert data["totweight"] == "990" and data["weight"] == "680;310"
    assert original.items[0].grams == 490


def test_ems_rejected_hs_only_for_explicit_hints():
    record = SimpleNamespace(state="rejected", error="Korea Post отклонила заявку. Код ERR-223")
    assert api.rejected_hs(record) is None
    record.error += ". Проверьте HS-код 0123456789 в таблице товаров EMS."
    assert api.rejected_hs(record) == "0123456789"
    record.state = "uncertain"
    assert api.rejected_hs(record) is None


def test_missing_weights_and_empty_invoice(parcel):
    s, p = parcel
    p.gross = 0
    with pytest.raises(ValueError, match="полный вес"):
        fields(p, s, "abc")
    p.gross = 990
    p.items[0].grams = 0
    with pytest.raises(ValueError, match="Строка 1 · вес"):
        fields(p, s, "abc")
    p.items = []
    with pytest.raises(ValueError, match="30 позиций"):
        fields(p, s, "abc")


@pytest.mark.parametrize("service,prefix", [("31", "EG"), ("32", "UP")])
def test_production_receipts_require_matching_postpaid_response(parcel, service, prefix):
    sender, p = parcel
    # SKUs now print on the invoice. Keep them distinct from the TEST watermark.
    p.items[0].part, p.items[1].part = "OIL-001", "AIR-002"
    p.service = service
    creds = koreapost.Credentials(
        key="test", customer="0011223344", security="0123456789ABCDEF", approval="TEST"
    )

    def reply(track, payment="12", ref="ref", extra=""):
        return httpx.Response(
            200,
            request=httpx.Request("POST", koreapost.PRODUCTION_URL),
            content=(
                f"<xsync><orderno>{ref}</orderno><regino>{track}</regino>"
                f"<prcpaymethcd>{payment}</prcpaymethcd><treatporegipocd>12345</treatporegipocd>"
                f"<exchgPoCd>AUSYD</exchgPoCd>{extra}</xsync>"
            ).encode(),
        )

    tracking = prefix + "000000001KR"
    with (
        patch.object(koreapost, "require_postpaid") as verify,
        patch("httpx.Client.post", return_value=reply(tracking)) as post,
    ):
        receipt = koreapost.apply_production(creds, p, sender, "ref")
        verify.assert_called_once_with(creds)
        assert post.call_args.args[0] == "https://eship.epost.go.kr/api.EmsApplyInsertReceiveTempCmdNew.ems"
        assert set(post.call_args.kwargs["data"]) == {"key", "option", "regData"}
        assert receipt["tracking"] == tracking and receipt["office_code"] == "12345"
        assert receipt["exchange"] == "AUSYD"
        for bad in (
            reply("MG000000001KR"), reply("PW000000001KR"),
            reply(("UP" if service == "31" else "EG") + "000000001KR"),
            reply(tracking, ref="other"), reply(tracking, extra="<regino>other</regino>"),
            reply(tracking, extra="<error_code>ERR-223</error_code>"),
            reply("", extra="<error_code>ERR-999</error_code>"),
        ):
            post.return_value = bad
            with pytest.raises(ValueError):
                koreapost.apply_production(creds, p, sender, "ref")
        post.return_value = reply(tracking, payment="10")
        with pytest.raises(koreapost.PaymentMismatch):
            koreapost.apply_production(creds, p, sender, "ref")
        post.return_value = reply("", extra="<error_code>ERR-223</error_code>")
        with pytest.raises(koreapost.Rejection):
            koreapost.apply_production(creds, p, sender, "ref")

    with (
        patch("reportlab.pdfgen.canvas.Canvas.drawString", autospec=True) as draw,
        patch("app.ems.label.Code128", autospec=True) as barcode,
    ):
        barcode.return_value.width = 150
        pdf = render(p, sender, "ref", "2026-01-01", receipt, production=True)
        assert pdf.count(b"/Type /Page\n") == 2
        strings = [call.args[3] for call in draw.call_args_list]
        assert strings.count(tracking) == 4 and barcode.call_count == 4
        assert "OIL-001" in strings and "AIR-002" in strings
        assert f"See Commercial Invoice {tracking}" in strings
        assert "12345" in strings and "AUSYD" in strings
        assert all("TEST" not in t and "PREVIEW" not in t and "NOT VALID" not in t for t in strings)
        for invalid in ({}, {"tracking": "MG000000001KR"}, {"prcpaymethcd": "10"}):
            with pytest.raises(ValueError):
                render(p, sender, "ref", "2026-01-01", receipt | invalid if invalid else {}, production=True)


def test_production_guard_duplicate_rejection_and_uncertain(monkeypatch, caplog):
    monkeypatch.setattr(money, "delivery_rate", lambda: "0.00075")
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    for table in (User, Setting, AuditEvent, EmsDocument, ShipmentStatus):
        table.__table__.create(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)

    def get_session():
        with session() as db:
            yield db

    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[get_db] = get_session
    client = TestClient(app)
    user = SimpleNamespace(role="manager", id=str(uuid4()))
    app.dependency_overrides[current_user] = lambda: user
    source = api.order(None, api.DEMO) | {"demo": False, "number": "INV"}
    settings = api.Settings(sender=source["sender"], credentials=koreapost.Credentials(
        key="test", customer="0011223344", security="0123456789ABCDEF", approval="TEST"
    ))
    monkeypatch.setattr(api, "settings", lambda db: settings)
    monkeypatch.setattr(tracking, "connection_settings", lambda db: (("https://example.test", "u", "p"), None))
    url = "/api/ems/invoices/" + str(uuid4())
    demo_url = "/api/ems/invoices/" + str(api.DEMO)
    body = dict(mode="production", revision=api.signature(source),
                parcel=source["parcel"].model_dump(), confirm=True)
    s3 = S3()
    receipt = {"tracking": "EG000000001KR", "prcpaymethcd": "12"}
    with (
        patch.object(api, "order", return_value=source),
        patch.object(api, "s3_client", return_value=s3),
        patch.object(api, "bucket", return_value="test"),
        patch.object(koreapost, "apply_production", return_value=receipt) as send,
        patch.object(tracking, "write_tracking", return_value="pending") as sync,
        patch.object(koreapost, "apply_dev") as dev,
    ):
        def submit(data, path=url):
            return client.post(path + "/documents", json=data)

        monkeypatch.delenv("EMS_PRODUCTION", raising=False)
        assert submit(body).status_code == 409
        monkeypatch.setenv("EMS_PRODUCTION", "1")
        assert client.get("/api/ems/settings").json()["mode"] == "production"
        assert submit(body, demo_url).status_code == 422
        assert submit(body | {"mode": "dev"}).status_code == 409
        for confirm in (False, 1, "true"):
            assert submit(body | {"confirm": confirm}).status_code == 422
        assert submit(body | {"revision": "a" * 64}).status_code == 409
        assert submit(body | {"mode": "preview", "confirm": False}).status_code == 409
        assert submit(body | {"parcel": body["parcel"] | {"hs_code": "123"}}).status_code == 422
        for key, value in [("hs", ""), ("description", "Part;bad"), ("hs", "12&34"), ("grams", 0)]:
            items = body["parcel"]["items"].copy()
            items[0] = items[0] | {key: value}
            invalid = body | {"parcel": body["parcel"] | {"items": items}}
            assert submit(invalid).status_code == 422
        recipient = body["parcel"]["recipient"] | {"region": "", "name": "Private Name"}
        invalid = body | {"parcel": body["parcel"] | {"recipient": recipient}}
        assert submit(invalid).status_code == 422
        event = next(r for r in reversed(caplog.records) if r.msg == "ems.validation")
        assert event.event_id == url.rsplit("/", 1)[1] and event.status == 422
        assert "Получатель · регион" in event.error_type and "Private Name" not in event.error_type
        source["blocked"] = ["closed"]
        assert submit(body | {"revision": api.signature(source)}).status_code == 422
        source["blocked"] = []
        send.assert_not_called()
        send.side_effect = koreapost.ContractError("postpaid")
        rejected = submit(body).json()
        assert rejected["state"] == "rejected"
        send.side_effect = None
        body["parcel"]["items"][0]["hs"] = "012345"
        body["parcel"]["items"][0]["description"] = "Oil filter & cap"
        issued = submit(body).json()
        assert send.call_args.args[1].items[0].hs == "012345"
        assert send.call_args.args[1].items[0].description == "Oil filter AND cap"
        assert issued["state"] == "saving" and issued["tracking"] == receipt["tracking"]
        assert issued["reference"] != rejected["reference"]
        assert issued["onec_sync"] == "pending" and sync.call_count == 1
        assert sync.call_args.args[1:] == (url.split("/")[-1], "INV", receipt["tracking"], "")
        changed = body | {"parcel": body["parcel"] | {"service": "32", "width": 12}}
        assert submit(changed).json()["existing"]
        s3.blocked = False
        base = "/api/ems/documents/" + issued["id"]
        invoice = client.get(base + "/invoice.pdf")
        assert invoice.status_code == 200 and "TEST" not in invoice.headers["Content-Disposition"]
        assert invoice.content.count(b"/Type /Page\n") == 1 and not s3.items
        assert client.post(base + "/save").json()["state"] == "ready"
        assert list(s3.items) == ["pdf_ems/production/" + issued["id"] + ".pdf"]
        assert issued["has_postage_free_label"]
        with patch.object(api, "render_record", wraps=api.render_record) as renderer:
            for fmt in ("a4", "label_printer", "small_label"):
                path = base + "/pdf?label_only=true&label_format=" + fmt
                for param, hidden in (("", True), ("&hide_postage=true", True), ("&hide_postage=false", False)):
                    label = client.get(path + param)
                    assert label.status_code == 200 and label.content.startswith(b"%PDF-")
                    assert ("NO-POSTAGE" in label.headers["Content-Disposition"]) == hidden
                    assert renderer.call_args.kwargs == dict(label_only=True, label_format=fmt, hide_postage=hidden)
        assert client.get(base + "/pdf").content == next(iter(s3.items.values()))
        for query in ("", "?label_only=true", "?label_only=true&label_format=label_printer",
                      "?label_only=true&label_format=small_label"):
            pdf = client.get(base + "/pdf" + query)
            assert pdf.content.startswith(b"%PDF-") and "TEST" not in pdf.headers["Content-Disposition"]
        assert client.post(base + "/regenerate").status_code == 409
        assert sync.call_count == 1
        sync.return_value = "synced"
        for _ in range(2):
            assert client.post(base + "/sync-tracking").json()["onec_sync"] == "synced"
        assert sync.call_count == 2
        docs = client.get("/api/ems/documents").json()
        assert all(d["mode"] == "production" for d in docs)
        assert any(d["id"] == issued["id"] and d["onec_sync"] == "synced" for d in docs)
        assert submit(body).json()["id"] == issued["id"]
        assert send.call_count == 2
        other_url = "/api/ems/invoices/" + str(uuid4())
        send.side_effect = TimeoutError
        unknown = submit(body, other_url).json()
        assert unknown["state"] == "uncertain" and not unknown["printable"]
        assert submit(changed, other_url).json()["id"] == unknown["id"]
        assert unknown["error_code"] == "TIMEOUT"
        assert send.call_count == 3 and sync.call_count == 2
        for d in (unknown, rejected):
            assert client.post("/api/ems/documents/" + d["id"] + "/sync-tracking").status_code == 409
            assert client.get("/api/ems/documents/" + d["id"] + "/invoice.pdf").status_code == 404
        assert sync.call_count == 2
        dev.assert_not_called()

        # Only an explicit replacement for this exact invoice and current track.
        source["current_tracking"] = receipt["tracking"]
        second = body | dict(revision=api.signature(source), reissue_of=issued["id"], confirm_reissue=True)
        assert submit(second | {"confirm_reissue": False}).status_code == 422
        assert submit(second | {"confirm": False}).status_code == 422
        assert submit(body | {"revision": second["revision"]}).status_code == 409
        monkeypatch.setattr(api, "check_replacement", lambda db: False)
        assert submit(second).status_code == 409
        monkeypatch.setattr(api, "check_replacement", lambda db: True)
        assert submit(second, other_url).status_code == 409
        source["blocked"] = ["closed"]
        assert submit(second | {"revision": api.signature(source)}).status_code == 422
        source["blocked"] = []
        source["current_tracking"] = "EG000000003KR"
        assert submit(second | {"revision": api.signature(source)}).status_code == 409
        source["current_tracking"] = receipt["tracking"]
        assert send.call_count == 3
        original = client.get(base + "/pdf").content
        send.side_effect = koreapost.Rejection("refused")
        denied = submit(second).json()
        assert denied["state"] == "rejected" and not denied["tracking"]
        send.side_effect = None
        send.return_value = receipt | dict(tracking="EG000000002KR", fee="50000", reservation="12345")
        second["parcel"]["items"][0]["hs"] = "123456"
        second["parcel"]["items"][0]["grams"] = 680
        result = submit(second).json()
        assert send.call_args.args[1].items[0].grams == 680
        assert send.call_args.args[1].items[0].hs == "123456"
        assert result["state"] == "ready" and result["id"] != issued["id"]
        assert result["previous_id"] == issued["id"] and result["reservation"] == "12345"
        assert result["fee_usd"] == "37.50" and result["fee_krw"] == "50000"
        assert sync.call_args.args[1:] == (url.split("/")[-1], "INV", result["tracking"], receipt["tracking"])
        assert submit(second).status_code == 409
        assert send.call_count == 5 and sync.call_count == 3
        assert client.post(base + "/sync-tracking").status_code == 409
        assert client.get(base + "/pdf").content == original and len(s3.items) == 2
        assert client.get("/api/ems/documents/" + result["id"] + "/pdf").content != original
        source["current_tracking"] = result["tracking"]
        third = second | dict(revision=api.signature(source), reissue_of=result["id"])
        send.side_effect = TimeoutError
        assert submit(third).json()["state"] == "uncertain"
        assert submit(third).json()["existing"]
        assert send.call_count == 6 and sync.call_count == 3
        monkeypatch.setattr(money, "delivery_rate", lambda: "0.00080")
        history = "/api/ems/documents?invoice_id=" + url.split("/")[-1]
        all_docs = client.get(history).json()
        assert len(all_docs) == 5
        current, previous = [d for d in all_docs if d["printable"]]
        assert current["line_count"] == previous["line_count"] == 2
        with session() as db:
            for doc, hs in ((current, "123456"), (previous, "012345")):
                record = db.get(EmsDocument, doc["id"])
                data = api.decrypt(record.snapshot, record.id)
                assert data["itemized"] and data["product_ids"] and api.saved_parcel(data).items[0].hs == hs
        assert current["id"] == result["id"] and current["fee_usd"] == "37.50"
        assert previous["replaced_by"] == current["id"] and not current["replaced_by"]
        assert client.get("/api/ems/documents?offset=-1").status_code == 422
        assert len(client.get("/api/ems/documents?offset=2").json()) == 4


@pytest.mark.parametrize("old", ["000000000123", "OTHER-ABC", "EG000000005KR"])
def test_confirm_different_tracking_before_first_issue_and_reissue(monkeypatch, old):
    engine = create_engine("sqlite://")
    for table in (User, Setting, AuditEvent, EmsDocument, ShipmentStatus):
        table.__table__.create(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setenv("EMS_PRODUCTION", "1")
    monkeypatch.setattr(money, "delivery_rate", lambda: "0.00075")
    monkeypatch.setattr(tracking, "connection_settings", lambda db: (("https://example.test", "u", "p"), None))
    user = SimpleNamespace(role="manager", id=str(uuid4()))
    ident = uuid4()
    source = api.order(None, api.DEMO) | {"demo": False, "number": "INV", "current_tracking": old}
    settings = api.Settings(sender=source["sender"], credentials=koreapost.Credentials(
        key="test", customer="0011223344", security="0123456789ABCDEF", approval="TEST"
    ))
    s3 = S3()
    s3.blocked = False
    body = api.Issue(mode="production", revision=api.signature(source), parcel=source["parcel"], confirm=True)
    receipt = {"tracking": "EG000000010KR", "prcpaymethcd": "12"}
    with (
        session() as db,
        patch.object(api, "order", return_value=source),
        patch.object(api, "settings", return_value=settings),
        patch.object(api, "s3_client", return_value=s3),
        patch.object(api, "bucket", return_value="test"),
        patch.object(api, "check_replacement", return_value=False) as check,
        patch.object(koreapost, "apply_production", return_value=receipt) as send,
        patch.object(tracking, "write_tracking", return_value="pending") as sync,
    ):
        def blocked(request):
            with pytest.raises(api.HTTPException) as exc:
                api.issue(ident, request, db, user)
            assert exc.value.status_code in (409, 422)
            db.rollback()

        blocked(body)
        consent = body.model_copy(update={"confirm_mismatch": True})
        blocked(consent)
        check.assert_called_once_with(db, mismatch=True)
        check.return_value = True
        source["current_tracking"] = "CHANGED"
        blocked(consent)
        source["current_tracking"] = old
        source["blocked"] = ["closed"]
        blocked(consent.model_copy(update={"revision": api.signature(source)}))
        source["blocked"] = []
        send.assert_not_called()
        doc = api.issue(ident, consent, db, user)
        assert doc["state"] == "ready" and doc["onec_sync"] == "pending"
        sync.assert_called_once_with(("https://example.test", "u", "p"), str(ident),
                                     "INV", receipt["tracking"], old, mismatch=True, package=None)
        assert api.issue(ident, consent, db, user)["existing"]
        assert send.call_count == 1
        sync.return_value = "conflict"
        tracking.sync_tracking(db, db.get(EmsDocument, doc["id"]), user.id)
        assert sync.call_args.args[-1] == old and sync.call_args.kwargs == {"mismatch": True, "package": None}
        source["current_tracking"] = "LEGACY-2"
        replacement = consent.model_copy(update={
            "revision": api.signature(source), "reissue_of": doc["id"], "confirm_reissue": True,
        })
        blocked(replacement.model_copy(update={"confirm_mismatch": False}))
        blocked(replacement.model_copy(update={"confirm_reissue": False}))
        send.return_value = receipt | {"tracking": "EG000000011KR"}
        sync.return_value = "synced"
        second = api.issue(ident, replacement, db, user)
        assert second["onec_sync"] == "synced" and send.call_count == 2
        assert sync.call_args.args[-1] == "LEGACY-2" and sync.call_args.kwargs == {"mismatch": True, "package": None}
        db.add(ShipmentStatus(document_id=doc["id"], invoice_id=str(ident),
                              tracking=doc["tracking"], status="accepted"))
        db.commit()
        history = api.recent(db, invoice_id=ident)
        assert history[1]["delivery"]["status"] == "accepted"
        assert history[0]["delivery"]["document_id"] == second["id"]
        assert history[0]["previous_delivery"] is None
        assert [row["previous_tracking"] for row in history] == ["LEGACY-2", old]
        assert history[1]["replaced_by"] == second["id"]
        assert len(s3.items) == 2
        source["current_tracking"] = ""
        empty = replacement.model_copy(update={"revision": api.signature(source), "reissue_of": second["id"]})
        blocked(empty.model_copy(update={"confirm_mismatch": False}))
        send.return_value = receipt | {"tracking": "EG000000012KR"}
        assert api.issue(ident, empty, db, user)["onec_sync"] == "synced"
        assert sync.call_args.args[-1] == "" and sync.call_args.kwargs == {"mismatch": False, "package": None}


def test_postal_fee_and_rounding(monkeypatch):
    monkeypatch.setattr(money, "delivery_rate", lambda: "")
    assert money.amounts({"fee": "15000"}) == {"fee_usd": "", "fee_krw": "15000"}
    assert money.amounts({"fee": "15000", "usd_per_krw": "0.000751"})["fee_usd"] == "11.27"
    for bad in (None, "NaN", "", "-15", "invalid"):
        assert money.amounts({"fee": bad}) == {}


@pytest.mark.parametrize("carrier,ems,fedex", [
    ("", False, False), ("  ", False, False), ("Fed ex", True, False),
    ("FEDEX Express", True, False), ("EMS Premium", False, True),
    ("Korea Post", False, True), ("Other", True, True),
])
def test_carrier_warnings(carrier, ems, fedex):
    assert invoices.carrier_mismatch(carrier) is ems
    assert invoices.carrier_mismatch(carrier, fedex=True) is fedex


@pytest.mark.parametrize("service,track", [("31", "EG000000019KR"), ("32", "UP000000019KR")])
def test_issue_ems_with_another_carrier_then_sync_after_upgrade(monkeypatch, service, track):
    engine = create_engine("sqlite://")
    for table in (User, Setting, AuditEvent, EmsDocument, ShipmentStatus):
        table.__table__.create(engine)
    monkeypatch.setenv("EMS_PRODUCTION", "1")
    sender, parcel = api.example()
    inv = SimpleNamespace(number="00НФ-001234", channel="TEST", tracking="", carrier="Fedex",
                          fedex_package_type="", tracking_package_write=True,
                          currency="840", closed=False, returns=False, date="2026-01-01",
                          shipping=Decimal("8.15"), amount=Decimal("50.25"),
                          items=[SimpleNamespace(amount=Decimal(i.cents) / 100, kind_name="MOBS", kind="01")
                                 for i in parcel.items])
    cfg = api.Settings(sender=sender, credentials=koreapost.Credentials(
        key="test", customer="0011223344", security="0123456789ABCDEF", approval="TEST"
    ))
    s3 = S3()
    s3.blocked = False
    ident, user = uuid4(), SimpleNamespace(id=str(uuid4()))
    with (
        sessionmaker(bind=engine, expire_on_commit=False)() as db,
        patch.object(invoices, "load", return_value=(inv, parcel)),
        patch.object(api, "settings", return_value=cfg),
        patch.object(api, "direct_secret", return_value={
            "name": "Test Export Co", "registration": "000-00-00000",
            "email": "fedex@example.com",
            "street": "7 Industrial-ro, Unit 1, Test District, Building B",
            "city": "Incheon", "postal": "22001", "phone": "+82 10 1234 5678",
        }) as profile,
        patch.object(api, "s3_client", return_value=s3),
        patch.object(api, "bucket", return_value="test"),
        patch.object(money, "delivery_rate", return_value=""),
        patch.object(koreapost, "apply_production", return_value={
            "tracking": track, "prcpaymethcd": "12",
        }) as send,
        patch.object(tracking, "connection_settings", return_value=(("url", "u", "p"), None)),
        patch.object(tracking, "check_replacement", return_value=False) as support,
        patch.object(tracking, "write_tracking", return_value="synced") as write,
    ):
        inv.closed = inv.returns = True
        assert len(api.order(db, ident)["blocked"]) == 2
        inv.closed = inv.returns = False
        form = api.invoice(ident, db, user)
        assert form["carrier_mismatch"] and not form["blocked"]
        assert form["item_kinds"] == ["MOBS", "MOBS"]
        profile.assert_called_with(db, "fedex.exporter")
        assert form["invoice_number"] == invoices.invoice_number(inv.number, invoices.issue_date())
        assert form["sender"].registration == "000-00-00000"
        assert not form["issues"]
        assert form["packaging_type"] == "YOUR_PACKAGING"
        assert len(form["packaging_types"]) == 11 and form["tracking_package_write"]
        request = api.Issue(
            mode="production", revision=form["revision"], confirm=True,
            packaging_type="FEDEX_BOX", include_shipping=True,
            parcel=parcel.model_copy(update={
                "service": service, "gross": 2375, "length": 40, "width": 25, "height": 16,
            }),
        )
        for invalid in (
            request.model_copy(update={"packaging_type": "UNKNOWN"}),
            request.model_copy(update={"parcel": request.parcel.model_copy(update={"height": 0})}),
            request.model_copy(update={"parcel": request.parcel.model_copy(update={"gross": 0})}),
        ):
            with pytest.raises(api.HTTPException) as exc:
                api.issue(ident, invalid, db, user)
            assert exc.value.status_code == 422
        send.assert_not_called()
        write.assert_not_called()
        profile.return_value["registration"] = "000-00-00001"
        with pytest.raises(api.HTTPException) as stale:
            api.issue(ident, request, db, user)
        assert stale.value.status_code == 409
        profile.return_value["registration"] = "000-00-00000"
        inv.amount += Decimal("0.01")
        invalid = request.model_copy(update={"revision": api.invoice(ident, db, user)["revision"]})
        with pytest.raises(api.HTTPException) as exc:
            api.issue(ident, invalid, db, user)
        assert exc.value.status_code == 422 and "Расхождение 0.01" in exc.value.detail
        send.assert_not_called()
        inv.amount = Decimal("50.25")
        doc = api.issue(ident, request, db, user)
        assert doc["state"] == "ready" and doc["onec_sync"] == "pending"
        assert send.call_args.args[1].service == service
        assert send.call_args.args[1].total == 4210
        actual = send.call_args.args[2]
        assert actual == form["sender"]
        payload = fields(send.call_args.args[1], actual, "ref")
        assert [payload[k] for k in ("totweight", "boxlength", "boxwidth", "boxheight")] == [
            "2375", "40", "25", "16",
        ]
        assert payload["weight"] == "490;310"
        assert payload["sender"] == "Test Export Co"
        assert payload["senderaddr1"] == profile.return_value["street"]
        assert payload["senderaddr2"] == payload["senderaddr3"] == "Incheon"
        assert payload["senderzipcode"] == "22001" and payload["senderemail"] == sender.email
        assert payload["receivemail"] == parcel.recipient.email == "recipient@example.com"
        for key in ("sendertelno", "sendermobile"):
            assert [payload[key + str(i)] for i in range(1, 5)] == ["82", "10", "1234", "5678"]
        record = db.get(EmsDocument, doc["id"])
        saved = api.decrypt(record.snapshot, record.id)
        assert saved["shipping_cents"] == 815 and saved["invoice_totals"]["source_total"] == "50.25"
        assert saved["invoice_number"] == form["invoice_number"]
        assert saved["sender"] == actual.model_dump()
        profile.side_effect = AssertionError("Reprinting must use the encrypted snapshot")
        with (
            patch("reportlab.pdfgen.canvas.Canvas.drawString", autospec=True) as draw,
            patch("reportlab.pdfgen.canvas.Canvas.drawRightString", autospec=True) as right,
        ):
            for paper in ("a4", "label_printer", "small_label"):
                api.render_record(record, label_only=True, label_format=paper)
                text = " ".join(c.args[3] for c in draw.call_args_list)
                assert all(c.args[3] != "Shipping" for c in draw.call_args_list)
                assert "Example Parts" not in text
                for expected in [actual.name, actual.registration, actual.street, actual.email,
                                 actual.phone, "See Commercial Invoice " + saved["invoice_number"]]:
                    assert expected in text
                draw.reset_mock()
                right.reset_mock()
            api.render_record(record)
            printed = [c.args[3] for c in draw.call_args_list + right.call_args_list]
            assert printed.count("Shipping") == printed.count("8.15") == printed.count("50.25") == 1
            assert "AWB " + track in printed and "Shipper/Exporter" in printed
            assert "Test Export Co, REG NO: 000-00-00000" in printed
            assert printed.count(actual.email) == 2 and "TEL: " + actual.phone in printed
            assert "Description of goods" in printed and printed.count("M-PID  /  Merchant SKU") == 2
            assert printed.count("NA") == 2 and printed.count("TEST-001") == 2
            assert not any("Reference" in t or "FedEx" in t for t in printed)
            assert any("Invoice No. " + saved["invoice_number"] in t for t in printed)
        support.assert_called_once_with(db, carrier_mismatch=True, package=True)
        parcel.gross = 3300  # Retry must use the issued measurements.
        write.assert_not_called()
        support.return_value = True
        assert api.retry_tracking(doc["id"], db, user)["onec_sync"] == "synced"
        write.assert_called_once_with(
            ("url", "u", "p"), str(ident), inv.number, track, "", mismatch=False,
            package=dict(fedex_package_type="FEDEX_BOX", weight_kg=2.375, length=40, width=25, height=16),
        )
        send.assert_called_once()


def test_onec_replacement_contract(monkeypatch):
    import json

    conn = ("https://example.test/base", "u", "p")
    ident = str(uuid4())
    old, new = "EG000000001KR", "UP000000002KR"
    cls = httpx.Client
    flags = {"ems_tracking_write": True}
    extra = {}

    def reply(request):
        assert request.url.path == "/base/hs/koravto/ems-tracking"
        if request.method == "GET":
            return httpx.Response(200, json=flags)
        assert json.loads(request.content) == dict(id=ident, number="INV", tracking=new, previous_tracking=old, **extra)
        return httpx.Response(200, json={"id": ident, "tracking": new})

    monkeypatch.setattr(tracking.httpx, "Client", lambda **kw: cls(transport=httpx.MockTransport(reply), **kw))
    monkeypatch.setattr(tracking, "connection_settings", lambda db: (conn, None))
    db = SimpleNamespace(commit=lambda: None)
    assert not tracking.check_replacement(db)
    flags["ems_tracking_replace"] = True
    assert tracking.check_replacement(db)
    assert not tracking.check_replacement(db, package=True)
    flags["tracking_package_write"] = True
    assert tracking.check_replacement(db, package=True)
    assert not tracking.check_replacement(db, carrier_mismatch=True)
    flags["carrier_independent_tracking"] = True
    assert tracking.check_replacement(db, carrier_mismatch=True)
    assert tracking.write_tracking(conn, ident, "INV", new, old) == "synced"
    assert not tracking.check_replacement(db, mismatch=True)
    flags["ems_tracking_mismatch"] = True
    assert tracking.check_replacement(db, mismatch=True)
    old = "000000000123"
    extra["confirm_mismatch"] = True
    assert tracking.write_tracking(conn, ident, "INV", new, old, mismatch=True) == "synced"
    assert tracking.write_tracking(conn, ident, "INV", new, "", mismatch=True) == "conflict"


@pytest.mark.parametrize("status,expected", [
    (200, "synced"), (409, "conflict"), (403, "pending"), (404, "pending"), (500, "pending")
])
def test_onec_sync_endpoint(monkeypatch, status, expected):
    invoice_id, track = str(uuid4()), "UP000000001KR"
    conn = ("https://example.test/base", "u", "p")
    response = {"id": invoice_id, "tracking": track}
    cls = httpx.Client

    def reply(request):
        import json

        assert request.method == "POST"
        assert request.url.path == "/base/hs/koravto/ems-tracking"
        assert json.loads(request.content) == {"id": invoice_id, "number": "INV", "tracking": track}
        return httpx.Response(status, json=response)

    monkeypatch.setattr(tracking.httpx, "Client", lambda **kw: cls(transport=httpx.MockTransport(reply), **kw))
    assert tracking.write_tracking(conn, invoice_id, "INV", track) == expected
    if status == 200:
        response["id"] = str(uuid4())
        assert tracking.write_tracking(conn, invoice_id, "INV", track) == "pending"
        response.update(id=invoice_id, tracking="other")
        assert tracking.write_tracking(conn, invoice_id, "INV", track) == "pending"
    if status == 404:
        response.update(error="invoice_not_found")
        assert tracking.write_tracking(conn, invoice_id, "INV", track) == "conflict"


def test_shipping_prints_once_after_all_pages(parcel):
    sender, p = parcel
    p.items = p.items * 8
    with (
        patch("reportlab.pdfgen.canvas.Canvas.drawString", autospec=True) as draw,
        patch("reportlab.pdfgen.canvas.Canvas.drawRightString", autospec=True) as right,
    ):
        render(p, sender, "TEST", "2026-01-01", {}, shipping_cents=815)
        printed = [c.args[3] for c in draw.call_args_list + right.call_args_list]
        assert printed.count("COMMERCIAL INVOICE") == 2
        assert printed.count("Shipping") == printed.count("INVOICE TOTAL") == 1
        assert printed.count("8.15") == printed.count("344.95") == 1
        assert printed.index("Shipping") > max(i for i, t in enumerate(printed) if t == "Air filter")


@pytest.mark.parametrize(("http_status", "xml", "code", "state"), [
    (200, "<error_code>ERR-999</error_code>", "ERR-999", "uncertain"),
    (200, "<error_code>ERR-223</error_code><reqno>123</reqno>", "ERR-223", "uncertain"),
    (200, "<error_code>ERR-111</error_code>", "ERR-111", "rejected"),
    (200, "<error_code>ERR-223</error_code>", "ERR-223", "rejected"),
    (503, "<error_code>ERR-111</error_code>", "ERR-111", "uncertain"),
    (502, "<broken", "HTTP_ERROR", "uncertain"),
    (200, "<broken", "INVALID_XML", "uncertain"),
    (200, "<orderno>other</orderno>", "ORDER_MISMATCH", "uncertain"),
    (200, "<orderno>ref</orderno>", "MISSING_TRACK", "uncertain"),
    (200, "<orderno>ref</orderno><regino>other</regino>", "INVALID_TRACK", "uncertain"),
    (200, "<orderno>ref</orderno><regino>EG000000001KR</regino>", "PAYMENT_MISMATCH", "uncertain"),
    (200, "<error_code>ERR-223</error_code><reqno>123</reqno><reqno/>",
     "DUPLICATE_FIELD", "uncertain"),
    (200, "<error_code>ERR-223</error_code><receiveseq>abc</receiveseq><receiveseq/>",
     "DUPLICATE_FIELD", "uncertain"),
    (200, "<error_code>ERR-111</error_code><error_code>ERR-223</error_code>",
     "DUPLICATE_FIELD", "uncertain"),
])
def test_ems_failure_history(monkeypatch, http_status, xml, code, state):
    """Use a real ORM transaction and a simulated postal response, never the network."""
    engine = create_engine("sqlite://")
    for model in (User, AuditEvent, EmsDocument):
        model.__table__.create(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)
    ident = uuid4()
    user = SimpleNamespace(role="manager", id=str(uuid4()))
    source = api.order(None, api.DEMO) | {"demo": False, "number": "INV"}
    creds = koreapost.Credentials(
        key="test-key", customer="0011223344", security="0123456789ABCDEF", approval="TEST"
    )
    body = api.Issue(mode="production", confirm=True, revision=api.signature(source),
                     parcel=source["parcel"])
    monkeypatch.setenv("EMS_PRODUCTION", "1")
    monkeypatch.setattr(money, "delivery_rate", lambda: "0.00075")
    monkeypatch.setattr(api, "settings", lambda db: api.Settings(credentials=creds))
    monkeypatch.setattr(api, "order", lambda db, invoice_id: source)
    monkeypatch.setattr(api, "order_reference", lambda _: "ref")
    message = "receiveaddr1 누락 private@example.com key=test-key HSCODE : 8421311000"
    reply = f"<xsync>{xml}<message>{message}</message></xsync>"
    with (
        patch.object(koreapost, "require_postpaid"),
        patch("httpx.Client.post", return_value=httpx.Response(http_status, text=reply)) as send,
        patch.object(api, "sync_tracking") as write,
        session() as db,
    ):
        result = api.issue(ident, body, db, user)
        assert result["state"] == state and not result["printable"] and not result["tracking"]
        assert result["error_code"] == code and result["error_stage"] == "R01-01"
        assert result["error_http_status"] == http_status and code in result["error"]
        if state == "uncertain":
            assert "Повтор отключён" in result["error"]
            assert api.issue(ident, body, db, user)["existing"]
        if code == "ERR-111":
            assert "регион получателя" in result["error"]
        expected_hs = "8421311000" if code == "ERR-223" and state == "rejected" else None
        assert result["rejected_hs"] == expected_hs
        send.assert_called_once()
        write.assert_not_called()
    with session() as db:
        doc = db.get(EmsDocument, result["id"])
        history = api.recent(db, user, ident)
        assert len(history) == 1 and history[0]["error"] == result["error"]
        assert len(doc.error) <= 100
        assert "protected" not in str(history) and "protected" not in str(result)
        for text in (str(doc.receipt), doc.error, str(result), str(history)):
            assert "private@example.com" not in text and "test-key" not in text
        if "<broken" not in xml:
            reason = api.decrypt(doc.receipt["failure"]["protected"], "ems.failure:" + doc.id)
            assert reason["message"].startswith("receiveaddr1 누락")
            assert "test-key" not in str(reason) and "<xsync>" not in str(reason)


def test_contract_diagnostic_and_transport(parcel):
    sender, p = parcel
    creds = koreapost.Credentials(
        key="test", customer="0011223344", security="0123456789ABCDEF", approval="TEST"
    )
    with patch.object(koreapost, "HTTPSConnection") as https, patch("httpx.Client.post") as post:
        response = https.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = (
            b"<xsync><error_code>ERR-123</error_code><message>apprno private</message></xsync>"
        )
        with pytest.raises(koreapost.ContractError) as err:
            koreapost.apply_production(creds, p, sender, "ref")
        assert err.value.code == "ERR-123" and "номер договора" in str(err.value)
        assert "private" not in str(err.value)
        response.read.return_value = (
            b"<xsync><error_code>ERR-111</error_code><error_code/>"
            b"<contractinfo><apprno>TEST</apprno><prcpaymethcd>12</prcpaymethcd>"
            b"</contractinfo></xsync>"
        )
        with pytest.raises(koreapost.ContractError) as err:
            koreapost.apply_production(creds, p, sender, "ref")
        assert err.value.code == "DUPLICATE_FIELD"
        https.return_value.request.side_effect = TimeoutError("private")
        with pytest.raises(koreapost.ContractError) as err:
            koreapost.apply_production(creds, p, sender, "ref")
        assert err.value.code == "TIMEOUT" and "private" not in str(err.value)
        post.assert_not_called()
    for exc, code in (
        (httpx.ReadTimeout("private"), "READ_TIMEOUT"),
        (httpx.ConnectTimeout("private"), "CONNECT_TIMEOUT"),
        (httpx.ConnectError("private"), "CONNECTION_ERROR"),
        (RuntimeError("private"), "INTERNAL_ERROR"),
    ):
        diagnosis = api.technical_error(exc)
        assert diagnosis.code == code and "private" not in str(diagnosis)
