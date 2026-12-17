import sqlite3
from contextlib import closing
from uuid import uuid4

import pytest

from app.ems import api, build_regions, regions
from app.ems.parcel import fields


def row(country, key, state, code="", county="", city="Town"):
    return "\t".join((country, key, city, state, code, county, "", "", "", "0", "0", "1")).encode()


@pytest.fixture
def index(tmp_path, monkeypatch):
    path = tmp_path / "regions.db"
    monkeypatch.setattr(regions, "INDEX", path)
    with closing(sqlite3.connect(path)) as db:
        build_regions.create_tables(db)
        build_regions.ingest(db, [
            row("AU", "2000", "New South Wales", "NSW"),
            row("AU", "2000", "New South Wales", "NSW", city="Another town"),
            row("AU", "2620", "New South Wales", "NSW"),
            row("AU", "2620", "Australian Capital Territory", "ACT"),
            row("AU", "2620", "New South Wales", "NSW"),
            row("BE", "2000", "Flanders"),
            row("DE", "01234", "Sachsen"),
            row("DE", "12345", "Sachsen"),
            row("DE", "12345", ""),
            row("FR", "75001", "Île-de-France"),
            row("GB", "AB1", "England", "ENG", "County"),
            row("AE", "12345 67890", "", "03"),
        ], names={"AE.03": "Dubai"})
        build_regions.ingest(db, [
            row("GB", "AB1 2CD", "England", "ENG", "County"),
            row("GB", "AB1 3CD", "England", "ENG", "East"),
            row("GB", "AB1 3CD", "England", "ENG", "West"),
        ], "GB")
        db.commit()
    return path


def test_exact_keys_and_conflicts(index):
    assert regions.lookup("GB", "ab12cd") == "County"
    assert regions.lookup("GB", "AB1") == ""
    assert regions.lookup("GB", "AB1 3CD") == ""
    assert regions.lookup("GB", "AB1 9CD") == ""
    assert regions.lookup("AU", "2000") == "NSW"
    assert regions.lookup("BE", "2000") == "Flanders"
    assert regions.lookup("AU", "2620") == ""
    assert regions.lookup("DE", "012-34") == "Sachsen"
    assert regions.lookup("DE", "1234") == ""
    assert regions.lookup("DE", "12345") == ""
    assert regions.lookup("FR", "75001") == "Ile-de-France"
    assert regions.lookup("AE", "12345 67890") == "Dubai"
    assert api.postal_region(api.PostalAddress(country="au", postal="2000")) == {"region": "NSW"}
    for cc, zip_code in [("", "2000"), ("AU", ""), ("ZZ", "2000"), ("AU", "20*00")]:
        assert regions.lookup(cc, zip_code) == ""


@pytest.mark.parametrize("service", ["31", "32"])
def test_invoice_prefill_is_editable_and_does_not_change_revision(index, monkeypatch, service):
    source = api.order(None, api.DEMO) | {"demo": False}
    p = source["parcel"]
    p.service = service
    p.recipient.region = ""
    digest = api.signature(source)
    monkeypatch.setattr(api, "order", lambda db, ident: source.copy())
    result = api.invoice(uuid4(), None)
    assert result["revision"] == digest
    assert result["region_source"] == "geonames"
    assert not result["issues"] and not p.recipient.region
    edited = result["parcel"]
    assert fields(edited, source["sender"], "TEST")["receiveaddr1"] == "NSW"
    edited.recipient.region = "Manager"
    assert fields(edited, source["sender"], "TEST")["receiveaddr1"] == "Manager"
    assert not p.recipient.region
    p.recipient.postal = "2620"
    unknown = api.invoice(uuid4(), None)
    assert unknown["region_source"] == "empty"
    assert not unknown["parcel"].recipient.region
    assert "Получатель · регион" in unknown["issues"]
    p.recipient.region = "From 1C"
    monkeypatch.setattr(regions, "lookup", lambda *args: pytest.fail("overrode 1C"))
    assert api.invoice(uuid4(), None)["parcel"].recipient.region == "From 1C"


def test_unavailable_index_does_not_break_manual_input(index):
    index.unlink()
    assert regions.lookup("AU", "2000") == ""
    assert not index.exists()
    index.write_bytes(b"not a database")
    assert regions.lookup("AU", "2000") == ""
