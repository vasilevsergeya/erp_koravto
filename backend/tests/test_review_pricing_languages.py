"""Owner's fixtures for customer prices, one-time languages and protected values."""

import asyncio
import importlib.util
import json
import sqlite3
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.api import parts_pricing as api
from app.services import parts_pricing as pricing
from app.services.catalog_quotes import STOCK_LABELS, lookup_part, quote_lines
from app.services.dialog_languages import SUPPORTED_LANGUAGES, text_language
from app.services.sales_drafts import public_facts
from app.services.supplier_facts import CatalogKind, fetch_part, outcome
from app.services.translation_values import changed

FIXTURES = Path(__file__).with_name("fixtures")


def test_first_message_corpus():
    corpus = json.loads((FIXTURES / "first_languages.json").read_text())
    assert len(corpus) == 6 and all(len(rows) == 10 for rows in corpus.values())
    for language, messages in corpus.items():
        for i, message in enumerate(messages):
            inferred = text_language(message)
            assert inferred in (None, language), (language, i)
            if language != "en" and len(message.split()) >= 5:
                assert inferred == language, (language, i)
    assert len(SUPPORTED_LANGUAGES) == 20
    assert text_language("Hyundai Tucson") is None
    assert text_language("dit is een goede auto voor een lange reis") == "nl"
    assert text_language("Minulla olisi kysymys tämän auton varaosan hinnasta.") is None


def test_first_messages_across_related_languages():
    corpus = json.loads((FIXTURES / "first_languages_multilingual.json").read_text())
    assert set(corpus) == {"pt", "it", "uk", "pl", "tr", "nl", "id"}
    for language, messages in corpus.items():
        assert len(messages) == 5
        for message in messages:
            assert text_language(message) in (language, None), (language, message)
    for shared_word in ("pedido", "hallo", "filtro", "para", "este", "dos"):
        assert text_language(shared_word) is None
    assert text_language("Bom dia, cuánto cuesta?") is None


@pytest.mark.parametrize(
    "a,b",
    [
        ("5–10", "5-10"),
        ("Срок 5–10 дней", "Lead time 5-10 days"),
        ("1 250 долларов", "$1,250"),
        ("USD 1250", "1\u202f250 USD"),
        ("USD 1,250.50", "1\u00a0250,50 долларов"),
        ("EUR 1,250,000", "1 250 000 euros"),
    ],
)
def test_equivalent_amount(a, b):
    assert not changed(a, b)


@pytest.mark.parametrize(
    "a,b",
    [
        ("USD 1,250.50", "$125.50"),
        ("5–10", "5-11"),
        ("USD 1,25", "125 USD"),
        ("Order AB-1234", "Order AB1234"),
        ("25 USD", "25 EUR"),
        ("https://example.invalid/5–10", "https://example.invalid/5-10"),
    ],
)
def test_altered_amount(a, b):
    assert changed(a, b)


def build_catalog(tmp_path, monkeypatch):
    catalog = tmp_path / "catalog.sqlite"
    with sqlite3.connect(catalog) as db:
        db.execute(
            "CREATE TABLE articles(part_number,nomenclature_type,newest_year,extra_markup_krw, price_krw, sale_price_usd)"
        )
        db.executemany(
            "INSERT INTO articles VALUES (?,?,?,?,?,NULL)",
            [
                ("X100", "MOBS", 2012, 10000, 295000),
                ("X100", "RENAULT", None, 15000, 200000),
                ("R.100", "RENAULT", None, 7000, 200000),
                ("X200", "MOBS", 2012, 0, 295000),
            ],
        )
    monkeypatch.setattr(pricing, "CATALOG", catalog)
    return catalog


def feed(part):
    client = AsyncMock()
    client.mobis_price.return_value = {
        "part_number": part,
        "price_HYUNDAI": 290000,
        "price_KIA": 295000,
        "english_name": "FILTER",
    }
    client.mobis_stores.return_value = {
        "part_number": part,
        "brands": [{"brand": "HYUNDAI", "stores": []}, {"brand": "KIA", "stores": []}],
    }
    client.renault_parts.return_value = {
        "items": [{"part_number": part, "price": 200000, "stock": 1}]
    }
    return client


def test_same_price_across_entry_points(tmp_path, monkeypatch):
    catalog = build_catalog(tmp_path, monkeypatch)
    expr = "0.001*W+0*EXP(-W/10000)"
    formula = pricing.SaleFormula.parse(expr)
    monkeypatch.setattr(api, "pricing_expression", lambda db: expr)
    # Exercise the actual catalog rebuild logic with the same purchase and markup.
    builder = Path(__file__).resolve().parents[2] / "deploy/scripts/build_nomenclature.py"
    monkeypatch.syspath_prepend(str(builder.parent))
    spec = importlib.util.spec_from_file_location("build_nomenclature", builder)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with sqlite3.connect(catalog) as db:
        db.execute("ATTACH ':memory:' AS previous")
        db.execute("CREATE TABLE previous.articles AS SELECT * FROM articles")
        db.execute("CREATE TABLE previous.catalog_pricing(id,formula)")
        db.execute("INSERT INTO previous.catalog_pricing VALUES(1,?)", (expr,))
        db.execute("CREATE TABLE catalog_pricing(id,formula)")
        module.restore_markups(db, expr)
        rebuilt = db.execute(
            "SELECT sale_price_usd FROM articles WHERE part_number='X100' AND nomenclature_type='MOBS'"
        ).fetchone()[0]
    assert api.mobis_sale_prices("X100", 290000, 295000, object()) == {
        "sale_usd_HYUNDAI": "300.00",
        "sale_usd_KIA": "305.00",
    }
    for part, expected, kind in [
        ("X100", "305.00", CatalogKind.LIKELY_UNAVAILABLE),
        ("X200", "295.00", CatalogKind.UNAVAILABLE),
        ("ABSENT1", "295.00", CatalogKind.CHECK_STOCK),
        ("R.100", "207.00", CatalogKind.AVAILABLE),
    ]:
        client = feed(part)
        fact = asyncio.run(fetch_part(client, part, formula))
        assert outcome(fact, 2012, 300).kind == kind
        basis = public_facts([fact], {})
        assert next(f["value"] for f in basis if f["kind"] == "usd") == expected
        assert any(f["kind"] == "extra_markup_krw" for f in basis)
        entry = {"status": "unavailable"}
        asyncio.run(lookup_part(client, part, formula, False, entry))
        quoted = quote_lines(
            [dict(name="catalog_price", arguments={"part_number": part}, result=entry)],
            STOCK_LABELS["en"],
            stock=False,
        )
        assert expected + " USD" in quoted and quoted.count(" USD") == 1
        if part == "X100":
            assert rebuilt == expected and "300.00 USD" not in quoted
    client = feed("X100")
    client.mobis_price.return_value.update(price_HYUNDAI=0, price_KIA=None)
    fact = asyncio.run(fetch_part(client, "X100", formula))
    assert fact["renault"]["usd"] == "215.00" and fact["renault"]["extra_markup_krw"] == 15000
    assert pricing.amount_usd(formula, 0, 10000) is None


def test_catalog_failure_never_quotes(tmp_path, monkeypatch):
    monkeypatch.setattr(pricing, "CATALOG", tmp_path / "missing.sqlite")
    monkeypatch.setattr(api, "pricing_expression", lambda db: pricing.DEFAULT_FORMULA)
    formula = pricing.SaleFormula.parse(pricing.DEFAULT_FORMULA)
    for part in ["X100", "R.100"]:
        fact = asyncio.run(fetch_part(feed(part), part, formula))
        assert outcome(fact, 2012, 300).kind == CatalogKind.CHECK_PRICE
        assert [f["value"] for f in public_facts([fact], {})] == ["error"]
        entry = {"status": "unavailable"}
        asyncio.run(lookup_part(feed(part), part, formula, False, entry))
        assert entry["error_code"] == "catalog_unavailable" and not entry.get("unit_usd")
    with pytest.raises(HTTPException) as exc:
        api.mobis_sale_prices("X100", 1, 2, object())
    assert exc.value.status_code == 503


def test_renault_reimport_preserves_markup(tmp_path):
    script = Path(__file__).resolve().parents[2] / "deploy/scripts/import_renault_nomenclature.py"
    spec = importlib.util.spec_from_file_location("renault_import", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    catalog, source = tmp_path / "catalog", tmp_path / "epc"
    with sqlite3.connect(catalog) as db:
        db.executescript("""
            CREATE TABLE articles(part_number,nomenclature_type,english_name,price_krw,sale_price_usd,
                net_weight_kg,cube_volume_cm3,length_cm,width_cm,height_cm,model_count,newest_year,
                extra_markup_krw INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(part_number,nomenclature_type));
            CREATE TABLE nomenclature_types(code PRIMARY KEY);
            CREATE TABLE models(id PRIMARY KEY,brand,model_code,year);
            CREATE TABLE article_models(part_number,nomenclature_type,model_id, PRIMARY KEY(part_number,nomenclature_type,model_id));
            CREATE TABLE catalog_pricing(id,formula);
            INSERT INTO models VALUES (1,'Renault Samsung','M1',2021);
            INSERT INTO catalog_pricing VALUES(1,'0.001*W+0*EXP(-W/10000)');
            INSERT INTO articles(part_number,nomenclature_type,extra_markup_krw) VALUES ('R.100','RENAULT',7000);
        """)
    with sqlite3.connect(source) as db:
        db.execute(
            "CREATE TABLE details(part_no,part_name,price_krw,sale_price_usd,max_weight_kg,volume_ccm,evidence)"
        )
        db.execute(
            "INSERT INTO details VALUES (?,?,?,?,?,?,?)",
            ("R.100", "PART", 200000, 200, 1, 1, '{"models":["M1"]}'),
        )
    assert module.import_renault(catalog, source) == (1, 1)
    with sqlite3.connect(catalog) as db:
        assert db.execute(
            "SELECT price_krw,extra_markup_krw,sale_price_usd FROM articles"
        ).fetchone() == (200000, 7000, "207.00")
