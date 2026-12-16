"""Owner review 158–176. 172 lives in catalog health, 175 also runs 136–141."""

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from alembic import command
from alembic.config import Config
from fastapi import HTTPException
from sqlalchemy import select

from app.api.ai import ConfigInput, read_config, save_config
from app.core.db import SessionLocal
from app.core.settings import invalidate_settings, put_setting
from app.models import Conversation, Message, Setting, User, now, uid
from app.services.ai_config import AIConfig
from app.services.dialog_languages import profile_language, text_language
from app.services.reply_text import empty_form, site_form
from app.services.sales_drafts import assemble, collect
from app.services.translation_values import EditCheck, changed, confirm_edits
from tests.isolated_database import isolated_database
from tests.sales_acceptance import fixture
from tests.site_acceptance import FORM, INTRO, ORDER, SPANISH, USED, VIN
from tests.test_sales_0030 import DB, NUMBER, codes, draft, parse
from tests.test_sales_script_v32 import decision, output


@pytest.mark.parametrize("body,expected", [
    (FORM, "T32"), (INTRO, "T32"), (USED, "T72"),
    (FORM.upper().replace(" ", "   ").replace("\n", "\r\n"), "T32"),
    (USED.lower().replace(" ", "  "), "T72"),
], ids=["158", "159", "160", "158_spaces", "160_spaces"])
def test_empty_forms_without_model(body, expected):
    assert site_form(body) and empty_form(body)
    assert profile_language(body) is None and text_language(body) is None
    cfg, ctx, lookup, queries = fixture({"id": 158, "message": body})
    model = AsyncMock()
    model.response.side_effect = AssertionError("no model needed")
    for manual in (False, True):
        ctx["manual_requested"] = manual
        result = asyncio.run(assemble(model, cfg, ctx, lookup=lookup))
        assert result["kind"] == "template" and codes(result) == [expected]
    assert not queries


@pytest.mark.parametrize("value", ["97341-26100", "(97341-26100)", "97341 26100"])
def test_161_part_field(value):
    body = FORM + " " + value
    f = parse(body)
    assert f["parts"] == [NUMBER] and f["only_parts"] and not f["unconfirmed_parts"]
    assert codes(draft(body)) == ["T33"] and not empty_form(body)
    assert profile_language(body) is None
    assert parse(FORM + " " + "8" * 12)["parts"] == ["8" * 12]


def test_162_only_vin():
    body = FORM + " " + VIN
    assert parse(body)["vins"] == [VIN] and not empty_form(body)
    for manual in (False, True):
        with_form = draft(body, manual=manual)
        plain = draft(VIN, manual=manual)
        assert not codes(with_form) and with_form["kind"] == plain["kind"]
        assert with_form["reason"] == plain["reason"] and with_form["text"] == plain["text"]


def test_163_order_field():
    for label in ("Order number (if applicable): 7328", "Order number #7328",
                  "Order number (#7328):", "Order number: Nr. 7328"):
        f = parse(ORDER.replace("Order number (if applicable): 7328", label))
        assert f["orders"] == ["7328"] and not f["parts"]
    for digits in ("12345", "123456"):
        assert parse(ORDER.replace("7328", digits))["orders"] == [digits]


def test_164_only_customer_words():
    assert profile_language(FORM + "\n" + SPANISH) == profile_language(SPANISH) == "es"
    assert text_language(USED + "\n" + SPANISH) == "es"
    assert codes(draft(FORM + "\nHola!")) == ["T71"]
    for length in (200, 201):
        thanks = "Thanks" + "!" * (length - 6)
        body = FORM + "\n" + thanks
        assert parse(body)["wording"] == thanks
        result = draft(body, general={"courtesy_only": True, "no_reply": True})
        assert (result["kind"] == "no_reply") == (length == 200)


def test_165_generate_on_request():
    question = "Do you ship with DHL to Brazil?"
    auto, manual = (draft(question, manual=m, generation=["We will check DHL."]) for m in (False, True))
    assert manual["kind"] == auto["kind"] == "generate"
    assert manual["text"] == auto["text"] == "Hello!\n\nWe will check DHL."


def test_166_corrected_vin_acknowledged():
    for no_reply in (False, True):
        r = draft("Sorry, corrected VIN " + VIN, manual=True, general={"no_reply": no_reply})
        assert "Our manager will check" in r["text"]


@DB
def test_167_collect_vin_age():
    with isolated_database(), SessionLocal() as db:
        cfg, _, lookup, _ = fixture({"id": 167, "message": NUMBER})
        for days, expected in ((45, "T33"), (5, "T77")):
            conversation = Conversation(channel_id=uid(), chat_id=uid())
            db.add(conversation)
            db.flush()
            for age, incoming, body in ((days, True, VIN), (1, False, "Test"), (0, True, NUMBER)):
                db.add(Message(
                    conversation_id=conversation.id, channel_id=conversation.channel_id,
                    external_id=uid(), direction="in" if incoming else "out",
                    author_type="customer" if incoming else "manager",
                    status="inbound" if incoming else "sent", body=body,
                    created_at=now() - timedelta(days=age),
                ))
            db.flush()
            ctx = collect(db, conversation, cfg)
            assert ctx["older_vin"] == (days == 45)
            model = AsyncMock()
            model.response.return_value = output(decision())
            r = asyncio.run(assemble(model, cfg, ctx, lookup=lookup))
            assert codes(r) == [expected]
            if days == 45:
                assert VIN not in str(model.response.await_args)
                assert r["manager_note"] == "В переписке раньше был VIN: при необходимости сверьте номер"
                assert r["text"] == draft(NUMBER)["text"]
            else:
                assert "Клиент прислал VIN" in r["manager_note"]


def test_168_dotted_identifiers():
    for bad in ("2.2L", "2.0T", "1.6GDI", "3.5L", "R2.2", "10.5kg", "USD97.65", "97.65USD", "60.79usd"):
        assert not parse("price for " + bad)["parts"]
    for good in ("1234.567.890", "A12.34", "12.345", "77.120.001"):
        assert parse(good)["parts"] == [good]


@pytest.mark.parametrize("body,number", [
    ("I want to order 86511 2S000", "865112S000"), ("order 97341 26100", NUMBER)
])
def test_169_spaced_order_verb(body, number):
    cfg, ctx, lookup, queried = fixture({"id": 169, "message": body})
    f = ctx["features"]
    assert f["parts"] == f["unconfirmed_parts"] == [number] and not f["orders"]
    model = AsyncMock()
    model.response.return_value = output(decision())
    result = asyncio.run(assemble(model, cfg, ctx, lookup=lookup))
    assert queried == [number] and codes(result) == ["T33"] and number in result["text"]
    model.response.side_effect = [output(decision()), output({"paragraphs": ["Please clarify."]})]
    result = asyncio.run(assemble(model, cfg, ctx, lookup=AsyncMock(return_value=[])))
    assert not codes(result) and number not in result["text"]


def test_170_capitalize_after_greeting():
    result = draft("Test", generation=["Hello TEST, thank you for your message."])
    assert result["text"] == "Hello!\n\nThank you for your message."


@pytest.mark.parametrize("field,label", [("number_1c", "1C order"), ("sales_channel_number", "sales channel")])
def test_171_verified_order_number(field, label):
    order = {"number": "", field: "7328", "shipping_number": "TRACK-TEST"}
    snapshot = {"status": "matched", "clients": [{"orders": [order]}]}
    result = draft(label + " #7328", choices=["T19"], ctx_update={"orders": snapshot})
    assert codes(result) == ["T19"] and "#7328" in result["text"] and "TRACK-TEST" in result["text"]


def storefront(catalog="60.79", site="97.65"):
    async def lookup(quotes):
        for q in quotes:
            supplier = q.get("renault") or q["mobis"]["price"]
            supplier["usd"] = catalog
            q.update(catalog_usd=catalog, site_usd=site, site_url="https://crdi.online/products/test")
    return lookup


@pytest.mark.parametrize("body,expected", [(NUMBER, "T33"), (NUMBER + " " + VIN, "T77"),
                                           (NUMBER + " 865112S000", "T61")])
def test_173_catalog_in_template_and_checks(body, expected, monkeypatch):
    assert not AIConfig().use_higher_site_price
    result = draft(body, site=storefront())
    assert codes(result) == [expected]
    text = result["text"]
    assert text.count("USD 60.79") == (2 if expected == "T61" else 1)
    assert "97.65" not in text
    if expected != "T61":
        assert "https://crdi.online/products/test" in text
        assert result["price_notes"] == ["Цена: каталог 60.79, сайт 97.65. В ответе цена каталога"]
    edited = text.replace("60.79", "97.65")
    assert changed(text, edited)
    monkeypatch.setattr("app.services.ai_config.settings", lambda db: AIConfig())
    with pytest.raises(HTTPException) as exc:
        confirm_edits(None, EditCheck(), "test", "test", [], edited, text)
    assert exc.value.detail["code"] == "confirm_draft_values"
    assert "USD 60.79" in exc.value.detail["removed"] and "USD 97.65" in exc.value.detail["added"]


@pytest.mark.parametrize("higher,price", [(False, "60.79"), (True, "97.65")])
def test_173_175_renault(higher, price):
    cfg, ctx, lookup, _ = fixture({"id": 173, "message": "77.120.001"})
    cfg.use_higher_site_price = higher
    model = AsyncMock()
    model.response.side_effect = [
        output(decision()),
        output({"introduction": "Here is the price.", "availability": "Available.",
                "confirm": "Please confirm."}),
    ]
    r = asyncio.run(assemble(model, cfg, ctx, lookup=lookup, site_lookup=storefront()))
    assert r["kind"] == "generate" and "USD " + price in r["text"]
    assert [f["value"] for f in r["basis"]["facts"] if f["kind"] == "chosen_usd"] == [price]


def test_174_175_threshold_without_stores():
    below = draft(NUMBER, kinds=[2], site=storefront("280.07", None))
    other = storefront("280.07", "316.97")
    assert codes(draft(NUMBER, kinds=[2], site=other)) == codes(below) == ["T34"]
    assert codes(draft(NUMBER, kinds=[2], site=other, higher=True)) == ["T60"]


@DB
def test_176_migrate_and_switch():
    with isolated_database(), SessionLocal() as db:
        cfg = Config("alembic.ini")
        cfg.attributes["connection"] = db.connection()
        command.downgrade(cfg, "0029_checkout_shipping")
        put_setting(db, "ai.config", {"auto_prepare_thanks": True}, False, None)
        db.flush()
        command.upgrade(cfg, "head")
        row = db.scalar(select(Setting.value).where(Setting.key == "ai.config"))["value"]
        assert row == {"auto_prepare_thanks": True, "auto_prepare_email": False,
                       "use_higher_site_price": False}
        admin = User(id=uid(), role="admin", email=uid() + "@test.invalid", password_hash="")
        db.add(admin)
        db.commit()
        invalidate_settings()
        for enabled in (True, False):
            data = read_config(admin, db)
            assert data["config"]["use_higher_site_price"] is not enabled
            data["config"]["use_higher_site_price"] = enabled
            saved = save_config(ConfigInput(**data), admin, db)
            assert saved["config"]["use_higher_site_price"] is enabled
            assert read_config(admin, db)["config"]["auto_prepare_thanks"] is True
