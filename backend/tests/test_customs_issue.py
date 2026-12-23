"""Issue edited declarations against synthetic 1C data and mocked carrier endpoints."""

from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.api.onec_orders import declaration
from app.core.security import decrypt
from app.ems import api as ems
from app.ems import koreapost
from app.ems.customs import customs_snapshot, unit_usd
from app.ems.parcel import fields
from app.fedex.model import FedexDocument
from app.models import EmsDocument
from tests import test_ems, test_fedex

case = test_fedex.case


def edited(body, *, fedex=True):
    # Drop item 0, resize item 1, append a manual row at the minimum unit price.
    first, second = body["parcel"]["items"]
    body["parcel"]["items"] = [
        second | {"cents": 1001, "qty": 3},
        first | {"part": "XYZ-09", "description": "Bolt", "cents": 20},
    ]
    body["customs"] = {
        "total_cents": 1021,
        "rows": [{"source_index": 1}, {"source_index": None, "kind": "RNKR" if fedex else ""}],
    }
    return body


def check_snapshot(record):
    data = decrypt(record.snapshot, record.id)
    assert data["customs_cents"] == 1021 and data["customs_edited"] is True
    assert data["source_indices"] == [1, None]
    assert data["unit_usd"] == ["3.336667", "0.100000"]
    assert [(i["part"], i["qty"], i["cents"]) for i in data["parcel"]["items"]] == [
        ("TEST-002", 3, 1001), ("XYZ-09", 2, 20),
    ]
    return data


def fitted_price(body, cents):
    # Four units stay together, even when the amount is not divisible by four.
    item = body["parcel"]["items"][1]
    body["parcel"]["items"] = [item | {"qty": 4, "cents": cents}]
    body["customs"] = {"total_cents": cents, "rows": [{"source_index": 1, "fitted": True}]}
    return body


@pytest.mark.parametrize("cents,unit,correction", [
    (13333, "33.33", 1), (13334, "33.34", -2), (13335, "33.34", -1), (13336, "33.34", 0),
])
def test_fedex_fitted_price_keeps_one_line_and_archives_the_correction(case, cents, unit, correction):
    case.parcel.country = "DE"
    case.inv.items[1].kind_name = "RNKR"
    response = case.client.post(case.url, json=fitted_price(case.body(), cents))
    assert response.status_code == 200 and response.json()["state"] == "ready"
    detail = case.provider.call_args.args[1]["shipment"]["customsClearanceDetail"]
    line, = detail["commodities"]
    assert detail["totalCustomsValue"] == line["customsValue"] == {"amount": cents / 100, "currency": "USD"}
    assert line["unitPrice"] == {"amount": float(unit), "currency": "USD"}
    assert line["quantity"] == 4 and line["weight"]["value"] == 0.310
    assert line["regulatoryDetails"][0]["productId"] == "TEST-002_RNKR"
    with case.session() as db:
        record = db.get(FedexDocument, response.json()["id"])
        data = decrypt(record.snapshot, record.id)
        assert data["customs_cents"] == cents and data["customs_edited"] is True
        assert data["source_indices"] == [1] and data["unit_usd"] == [unit]
        item, = declaration(data).items
        assert item.sku == "TEST-002_RNKR" and item.rounding_cents == correction
        assert item.cents == int(item.unit_usd * 100) * item.qty + correction


@pytest.mark.parametrize("service", ["31", "32"])
def test_korea_post_fitted_price_preserves_line_total_and_manual_precision(service):
    sender, original = ems.example()
    body = edited({"parcel": original.model_dump()}, fedex=False)
    body["customs"]["rows"][1]["fitted"] = True
    body["parcel"]["items"][1].update(qty=4, cents=13333)
    body["customs"]["total_cents"] = 14334
    parcel = ems.Parcel.model_validate(body["parcel"] | {"service": service})
    customs = ems.Customs.model_validate(body["customs"])
    assert ems.invoices.check_lines(parcel, original, customs)
    payload = fields(parcel, sender, "TEST")
    assert payload["modelno"] == payload["mpid"] == payload["nspid"] == "TEST-002;XYZ-09"
    assert payload["number"] == "3;4" and payload["weight"] == "310;490"
    assert payload["value"] == "10.01;133.33" and parcel.total == 14334
    saved = customs_snapshot(parcel, True, customs)
    assert saved["unit_usd"] == ["3.336667", "33.33"]
    history = declaration(dict(saved, parcel=parcel.model_dump(), itemized=True), ems=True)
    items = history.model_dump(mode="json")["items"]
    assert "rounding_cents" not in items[0] and items[1]["rounding_cents"] == 1


def test_fitted_price_avoids_rounding_twice():
    # 10.499975 cents rounds to 0.105000 at legacy precision, but directly to 0.10 USD.
    assert str(unit_usd(419999, 40000)) == "0.105000"
    assert str(unit_usd(419999, 40000, fitted=True)) == "0.10"


def test_fitted_price_does_not_allow_duplicate_sources_or_supplied_corrections(case):
    body = fitted_price(case.body(), 13333)
    body["customs"]["rows"] *= 2
    body["parcel"]["items"] *= 2
    body["customs"]["total_cents"] *= 2
    assert case.client.post(case.url, json=body).status_code == 422
    for override in ({"fitted": 1}, {"fitted": "true"}, {"rounding_cents": 10}):
        body = fitted_price(case.body(), 13333)
        body["customs"]["rows"][0].update(override)
        assert case.client.post(case.url, json=body).status_code == 422
    case.provider.assert_not_called()
    case.write.assert_not_called()


@pytest.mark.parametrize("invoice", ["MANUAL", "ETD"])
def test_fedex_edited_values_reach_carrier_and_archive(case, invoice):
    case.parcel.country = "DE"
    before = case.parcel.model_dump()
    body = edited(case.body()) | {"invoice": invoice}
    with patch("reportlab.pdfgen.canvas.Canvas.drawString", autospec=True) as draw:
        response = case.client.post(case.url, json=body)
    assert response.status_code == 200 and response.json()["state"] == "ready"
    declaration = case.provider.call_args.args[1]["shipment"]["customsClearanceDetail"]
    assert declaration["totalCustomsValue"] == {"amount": 10.21, "currency": "USD"}
    lines = declaration["commodities"]
    assert [row["unitPrice"]["amount"] for row in lines] == [3.336667, 0.1]
    assert [row["customsValue"]["amount"] for row in lines] == [10.01, 0.2]
    assert [row["quantity"] for row in lines] == [3, 2]
    ids = ["TEST-002_MOBS", "XYZ-09_RNKR"]
    assert [row["regulatoryDetails"][0]["productId"] for row in lines] == ids
    if invoice == "MANUAL":
        labels = [c.args[3] for c in draw.call_args_list]
        assert all(sku in labels for sku in ids)
    with case.session() as db:
        data = check_snapshot(db.get(FedexDocument, response.json()["id"]))
        assert [row["mpid"] for row in data["product_ids"]] == ids
        assert [row["description"] for row in data["parcel"]["items"]] == [
            "Air filter (TEST-002)", "Bolt (XYZ-09)",
        ]
    assert case.parcel.model_dump() == before


def test_missing_sku_blocks_only_retained_rows(case):
    case.inv.items[0].kind_name = ""
    info = case.client.get(case.url.removesuffix("/documents")).json()
    assert info["product_ids"][0] is None
    assert info["product_ids"][1]["mpid"] == "TEST-002_MOBS"
    body = case.body()
    assert case.client.post(case.url, json=body).status_code == 422
    body["customs"] = {"total_cents": 4210, "rows": [{"source_index": 0}, {"source_index": 1}]}
    assert case.client.post(case.url, json=body).status_code == 422
    case.provider.assert_not_called()
    assert case.client.post(case.url, json=edited(body)).json()["state"] == "ready"


def test_customs_total_excludes_freight_with_1c_total_unchanged(case):
    body = case.body() | {"include_shipping": True}
    body["customs"] = {"total_cents": 4210, "rows": [{"source_index": 0}, {"source_index": 1}]}
    first, second = body["parcel"]["items"]
    first["cents"] += 1
    second["cents"] -= 1
    doc = case.client.post(case.url, json=body).json()
    assert doc["state"] == "ready"
    declaration = case.provider.call_args.args[1]["shipment"]["customsClearanceDetail"]
    assert declaration["totalCustomsValue"]["amount"] == 42.1
    assert declaration["commercialInvoice"]["freightCharge"]["amount"] == 8.15
    with case.session() as db:
        record = db.get(FedexDocument, doc["id"])
        saved = decrypt(record.snapshot, record.id)
        assert saved["customs_edited"] is True
        assert saved["customs_cents"] == 4210 and saved["shipping_cents"] == 815


def test_invalid_declarations_do_not_book(case):
    def reject(payload, status=422):
        assert case.client.post(case.url, json=payload).status_code == status

    body = edited(case.body())
    reject(body | {"include_shipping": True})
    reject(body | {"revision": "0" * 64}, 409)
    reject(body | {"customs": None}, 409)
    reject(body | {"customs": body["customs"] | {"total_cents": 1022}})
    reject(body | {"parcel": body["parcel"] | {"gross": 123}}, 409)
    for row in ({"source_index": None}, {"source_index": 1}, {"source_index": 2},
                {"source_index": True}, {"source_index": -1},
                {"source_index": None, "kind": "NO;CODE"}):
        req = edited(case.body())
        req["customs"]["rows"][1] = row
        reject(req)
    req = edited(case.body())
    req["customs"]["rows"].pop()
    reject(req)
    for field, value in (("part", "OTHER"), ("origin", "DE")):
        req = edited(case.body())
        req["parcel"]["items"][0][field] = value
        reject(req, 409)
    req = edited(case.body())
    req["parcel"]["items"][1]["cents"] = 19
    req["customs"]["total_cents"] = 1020
    reject(req)
    case.provider.assert_not_called()
    case.write.assert_not_called()


@pytest.mark.parametrize("service", ["31", "32"])
def test_korea_post_edited_rows_and_immutable_demo(case, monkeypatch, service):
    monkeypatch.setenv("EMS_PRODUCTION", "1")
    cfg = ems.Settings(sender=ems.example()[0], credentials=koreapost.Credentials(
        key="test", customer="0011223344", security="0123456789ABCDEF", approval="TEST"
    ))
    storage = test_ems.S3()
    storage.blocked = False
    track = "EG000000019KR" if service == "31" else "UP000000019KR"
    apply = Mock(return_value={"tracking": track, "prcpaymethcd": "12"})
    monkeypatch.setattr(ems, "settings", lambda db: cfg)
    monkeypatch.setattr(ems, "bucket", lambda: "mock")
    monkeypatch.setattr(ems, "s3_client", lambda: storage)
    monkeypatch.setattr(ems, "sync_tracking", Mock())
    monkeypatch.setattr(ems.money, "delivery_rate", lambda: "")
    monkeypatch.setattr(koreapost, "apply_production", apply)
    ident = uuid4()
    before = case.parcel.model_dump()
    with case.session() as db:
        EmsDocument.__table__.create(db.get_bind())
        form = ems.order(db, ident)
        body = edited({"parcel": form["parcel"].model_dump()}, fedex=False)
        body["parcel"]["service"] = service
        req = ems.Issue(**body, revision=ems.signature(form), mode="production", confirm=True)
        for override in ({"include_shipping": True}, {"revision": "0" * 64}):
            with pytest.raises(HTTPException):
                ems.issue(ident, req.model_copy(update=override), db, case.user)
        apply.assert_not_called()
        doc = ems.issue(ident, req, db, case.user)
        assert doc["state"] == "ready"
        check_snapshot(db.get(EmsDocument, doc["id"]))
        assert next(iter(storage.items.values())).startswith(b"%PDF-")
        _, parcel, sender, ref = apply.call_args.args
        payload = fields(parcel, sender, ref)
        assert payload["premiumcd"] == service
        assert payload["modelno"] == payload["mpid"] == payload["nspid"] == "TEST-002;XYZ-09"
        assert payload["value"] == "10.01;0.20" and payload["number"] == "3;2"
        assert case.parcel.model_dump() == before
        monkeypatch.setenv("EMS_PRODUCTION", "0")
        demo = req.model_copy(update={"mode": "preview", "revision": ems.signature(ems.order(db, ems.DEMO))})
        with pytest.raises(HTTPException) as exc:
            ems.issue(ems.DEMO, demo, db, case.user)
        assert exc.value.status_code == 422
