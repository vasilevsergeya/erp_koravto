"""Owner cases 111–155 and 157. Only synthetic messages and stub transports."""

import asyncio
import hashlib
import io
import os
import shutil
from unittest.mock import AsyncMock

import httpx
import pytest
from alembic import command
from alembic.config import Config
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import select, text

from app.core.db import SessionLocal
from app.models import QuickReply
from app.services import site_prices
from app.services.dialog_languages import profile_language
from app.services.draft_assembly import features, template_reply
from app.services.receipt_ocr import proof
from app.services.reply_templates import layout, render, signed_template
from app.services.reply_text import GREETINGS, paragraphs, salute
from app.services.sales_drafts import assemble
from app.services.sales_script import active, general_approved
from app.services.supplier_facts import CatalogAnswer, CatalogKind
from app.services.translation_values import changed
from app.services.translations import restore_paragraphs
from app.template_data.editions_0030 import approved_cards, rule_21
from tests.isolated_database import isolated_database
from tests.sales_acceptance import CARDS, fixture
from tests.synthetic_mail import mailbox_id, message_ref
from tests.test_sales_script_v32 import decision, output

NUMBER = "9734126100"
VIN = "X" * 14 + "123"
DB = pytest.mark.skipif(os.getenv("CRM_INTEGRATION_TEST") != "1", reason="isolated PostgreSQL")


def draft(
    body,
    *,
    choices=(),
    general=None,
    manual=False,
    language="en",
    kinds=None,
    media="text",
    ctx_update=None,
    generation=None,
    site=None,
    higher=False,
):
    spec = dict(id=111, message=body)
    if kinds:
        spec["supplier_kinds"] = kinds
    cfg, ctx, lookup, _ = fixture(spec)
    cfg.use_higher_site_price = higher
    ctx["block"][0]["kind"] = media
    ctx.update(manual_requested=manual, client_language=language, **(ctx_update or {}))
    ctx["features"] = features(ctx["block"])
    model = AsyncMock()
    model.response.side_effect = [
        output(decision(templates=list(choices), **(general or {}))),
        output({"paragraphs": generation or ["Thank you for the details."]}),
    ]
    return asyncio.run(assemble(model, cfg, ctx, lookup=lookup, site_lookup=site))


def codes(reply):
    return list(reply["basis"]["templates"])


def test_111_113_paragraphs_and_language():
    r = draft("Support", generation=["Hello!", "Hello! Thank you.", "We will check."])
    assert r["text"] == "Hello!\n\nThank you.\n\nWe will check."
    assert codes(draft("Support", generation=["Hello!"])) == ["T71"]
    assert (
        draft("Support", language="es", generation=["¡Hola! Gracias."])["text"]
        == "¡Hola!\n\nGracias."
    )
    for code, greeting in GREETINGS.items():
        assert paragraphs([greeting, "Test"]) == "Test"
        assert salute(code) == greeting
    assert paragraphs(["Hello, TEST! Thank you."]) == "Thank you."
    assert salute("ja", "Test") == "Hello!"
    assert paragraphs(["Hi there!", "List:\n• A\n• B", "End."]) == "List:\n• A\n• B\n\nEnd."


def test_114_117_layout():
    a = CatalogAnswer(NUMBER, CatalogKind.AVAILABLE, "19.87", "TEST")
    b = CatalogAnswer("865112S000", CatalogKind.UNAVAILABLE, "80.00", "TEST")
    single = template_reply(CARDS["T33"], [a], {}, "")
    assert single.startswith("Hello!\n\n") and "TEST\nPrice: USD 19.87" in single
    multiple = template_reply(CARDS["T61"], [a, b], {}, "")
    assert multiple.startswith("Hello!\n\nThank you for your inquiry.\n\n•")
    assert "Korea\n•" in multiple and "80.00" not in multiple
    assert "80.00" not in template_reply(CARDS["T34"], [b], {}, "")
    assert restore_paragraphs(single, single.replace("\n\n", "\n")) == single
    for ending in (
        "Best regards,\nTEST",
        "Best regards, TEST CRDI.ONLINE",
        "Best regards,\nCRDI.ONLINE",
    ):
        assert signed_template("Body\n\n" + ending, "TEST").count("Best regards") == 1


@pytest.mark.parametrize("body", ["Hi", "Buenas tardes", "Здравствуйте", "您好！"])
def test_118_greeting(body):
    assert codes(draft(body, choices=["T64"], general={"no_reply": True})) == ["T71"]


def test_119_123_payment_and_invoice():
    assert codes(draft("Order number:\nPart number:")) == ["T71"]
    for body, kind in [
        ("Test payment made. Thanks.", "text"),
        ("I have paid for the test order.", "image"),
    ]:
        r = draft(body, choices=["T64"], media=kind)
        assert codes(r) == ["T70"] and r["manager_note"] and r["manager_note"] not in r["text"]
    r = draft("Payment sent. When will you ship?", choices=["T70", "T41"], general={"topics": 2})
    assert r["kind"] == "template" and codes(r) == ["T70", "T41"]
    for context in (
        {"manual": ["7011"]},
        {"previous": [{"role": "out", "text": "Additional payment"}]},
    ):
        r = draft("Send a pay request for the test item.", choices=["T42"], ctx_update=context)
        assert r["reason"] == "invoice_request" and "T74" in r["manager_note"] and not codes(r)
    assert codes(draft("Please send an invoice", choices=["T42"])) == ["T42"]


def test_124_128_no_reply_guards():
    for body in [
        "Vehicle VIN for testing " + VIN,
        "Wholesale " + "a" * 1290,
        "?",
        "order 7328",
        NUMBER,
    ]:
        assert draft(body, general={"no_reply": True})["kind"] != "no_reply"
    for ping in ("?", "hello?"):
        r = draft("", ctx_update={"block": [dict(text=s, kind="text") for s in ("Earlier", ping)]})
        assert r["reason"] == "waiting_reply"
    assert draft("Details enclosed", manual=True)["text"] == draft("Details enclosed")["text"]
    assert draft("Thanks", general={"no_reply": True})["kind"] == "no_reply"
    assert codes(draft("Thanks", general={"no_reply": True}, manual=True)) == ["T64"]
    r = draft("Sorry, corrected VIN " + VIN, manual=True, general={"no_reply": True})
    assert r["kind"] == "generate" and "manager" in r["text"]


def test_129_135_vin_discount_and_cancel():
    for parts, kinds, code in [
        (NUMBER, [1], "T77"),
        (NUMBER, [2], "T34"),
        (NUMBER + " 865112S000", [1, 2], "T61"),
    ]:
        r = draft(parts + " " + VIN, kinds=kinds, general={"facts": ["compatibility"]})
        assert (
            codes(r) == [code]
            and "VIN" in r["manager_note"]
            and "compatibility" not in r["missing_facts"]
        )
    assert (
        draft("Will it fit? " + VIN, general={"facts": ["compatibility"]})["reason"]
        == "missing_compatibility"
    )
    r = draft("price for " + NUMBER + "? any discount?", general={"prohibitions": [56]})
    assert (
        codes(r) == ["T33"]
        and "discount" not in r["text"].lower()
        and "скидку" in r["manager_note"]
    )
    assert draft("Any discount on a test order?")["reason"] == "rule_56"
    assert codes(draft("Please cancel my order for the test item.", choices=["T21"])) == ["T21"]
    assert all(c not in CARDS for c in ("T22", "T73", "T74", "T75", "T76"))


@pytest.mark.parametrize(
    "base,cents,wanted,notice",
    [
        ("60.79", 9765, "97.65", "В ответе большая"),
        ("118.12", 11812, "118.12", ""),
        ("22.21", 2111, "22.21", "В ответе большая"),
        ("22.21", 2222, "22.22", ""),
        ("22.21", None, "22.21", "Цена на сайте не проверена"),
        ("22.21", 0, "22.21", "Товара нет на сайте"),
        ("710.00", 89704, "897.04", "В ответе большая"),
    ],
)
@pytest.mark.parametrize("higher", [False, True], ids=["173_catalog", "175_maximum"])
def test_136_141_site(base, cents, wanted, notice, higher):
    if not higher:
        wanted = base
        if notice == "В ответе большая":
            notice = f"Цена: каталог {base}, сайт {cents / 100:.2f}. В ответе цена каталога"
    number = "282312F860"
    calls = []

    def request(req):
        calls.append(req.url.path)
        if cents is None:
            raise httpx.ReadTimeout("timeout")
        if "suggest" in req.url.path:
            return httpx.Response(
                200,
                json={
                    "resources": {
                        "results": {"products": [{"handle": "other"}, {"handle": "original"}]}
                    }
                },
            )
        if "other" in req.url.path or not cents:
            return httpx.Response(
                200, json={"variants": [{"sku": number + "_OEM", "price": 71775}]}
            )
        return httpx.Response(
            200,
            json={
                "variants": [{"sku": number + "_MOBS", "price": cents, "compare_at_price": 99999}]
            },
        )

    async def lookup(quotes):
        quotes[0]["mobis"]["price"]["usd"] = base
        await site_prices.enrich(quotes, transport=httpx.MockTransport(request))

    for _ in range(2):
        r = draft(number, site=lookup, higher=higher)
        assert "USD " + wanted in r["text"]
        assert bool(r["price_notes"]) == bool(notice) and notice in " ".join(r["price_notes"])
        assert ("products/original" if cents else "search?q=" + number) in r["text"]
        assert changed(r["text"], r["text"].replace(wanted, "11.00"))
    assert calls.count("/search/suggest.json") == (4 if cents is None else 2)


def parse(body):
    return features([dict(kind="text", text=body)])


def test_142_151_identifiers():
    for v in (
        "1.7",
        "2.0",
        "2.2",
        "60.79",
        "371.52",
        "USD 97.65",
        "12.10.2026",
        "10.12.26",
        "VEHICLE2012",
        "SORENTO2015",
        "TUCSON2008",
        "8" * 12,
        "+" + "7" * 11,
        "00" + "6" * 12,
        "00" + "6" * 8,
        "EG" + "0" * 9 + "KR",
    ):
        assert not parse(v)["parts"]
    for prefix in ("PN ", "P/N ", "номер детали ", "part number "):
        assert parse(prefix + "8" * 12)["parts"] == ["8" * 12]
    for v in (NUMBER, "93300D4GL0WK", "85770N9100NNB", "MB00127256", "622905054R", "12.345"):
        assert parse("order " + v)["parts"] == [v]
    for v in ("86511 - 2S000", "I want to order 86511-2S000"):
        assert parse(v)["parts"] == ["865112S000"] and not parse(v)["orders"]
    for v in ("order 7328", "order #7328", "заказ 7328"):
        assert parse(v)["orders"] == ["7328"] and not parse(v)["parts"]


def test_152_154_limits_and_form():
    from app.services.ai_config import AIConfig

    assert draft("a" * 4989 + " " + NUMBER, general={"facts": ["price"]})["kind"] == "template"
    assert draft("a" * 6001)["reason"] == "block_too_long"
    assert not AIConfig().auto_prepare_email
    assert profile_language("Order number:\nPart number:") is None
    assert profile_language("Hola!") is None
    assert profile_language("https://example.invalid/path " + NUMBER + " " + VIN) is None


@DB
def test_155_migration_and_rollback():
    with isolated_database(), SessionLocal() as db:
        cfg = Config("alembic.ini")
        conn = db.connection()
        cfg.attributes["connection"] = conn
        current = active(db)["general"]
        rules = current["content"]["rules"]
        assert general_approved(db) and current["version"] == 3
        assert len(rules) == 66 and sum(len(r["rule"].split()) for r in rules) == 1196
        assert rules[20]["rule"] == rule_21()
        sql = select(QuickReply.template_code, QuickReply.body).where(
            QuickReply.template_code.is_not(None)
        )
        command.downgrade(cfg, "0035_task_kanban_order")
        assert dict(db.execute(sql).all()) == {k: v["body"] for k, v in approved_cards().items()}
        command.downgrade(cfg, "0029_checkout_shipping")
        assert len(db.execute(sql).all()) == 68 and not general_approved(db)
        conn.execute(
            text("UPDATE quick_replies SET body='Edited' WHERE template_code IN ('T01','T02')")
        )
        command.upgrade(cfg, "head")
        assert dict(db.execute(sql).all())["T01"] == "Edited"
        assert dict(db.execute(sql).all())["T02"] == "Edited"
        conn.execute(text("UPDATE quick_replies SET version=version+1 WHERE template_code='T77'"))
        with pytest.raises(RuntimeError, match="T77"):
            command.downgrade(cfg, "0029_checkout_shipping")


def test_157_templates_and_placeholders():
    cards = approved_cards()
    blob = "".join(cards[k]["body"] for k in sorted(cards)).encode()
    assert len(cards) == 76 and len(blob) == 31619
    assert (
        hashlib.sha256(blob).hexdigest()
        == "cff166b19581293cfd3fc3943bc7df35fceb8eb6788e3727733ad9da9a81cbc3"
    )
    expected_counts = [
        7,
        7,
        5,
        5,
        5,
        5,
        6,
        6,
        4,
        6,
        5,
        4,
        7,
        5,
        4,
        3,
        5,
        5,
        5,
        5,
        4,
        5,
        5,
        4,
        5,
        5,
        5,
        6,
        5,
        6,
        6,
        7,
        6,
        5,
        5,
        6,
        5,
        7,
        6,
        4,
        3,
        4,
        6,
        5,
        5,
        5,
        4,
        4,
        6,
        5,
        4,
        5,
        4,
        7,
        5,
        4,
        5,
        5,
        5,
        4,
        3,
        2,
        3,
        2,
        2,
        2,
        2,
        6,
        2,
        6,
        7,
        6,
        7,
        5,
        7,
    ]
    assert [
        len(cards[k]["body"].split("\n\n")) for k in sorted(cards) if k != "T61"
    ] == expected_counts
    for code, card in cards.items():
        layout(code, card["body"])
    for value in ("A-" + "0" * 39, "42!", "АБВ"):
        with pytest.raises(ValueError):
            render(
                "T74", cards["T74"]["body"], dict(invoice_id=value, order_no="7001", amount="2"), []
            )
    assert "A-b9" in render(
        "T74", cards["T74"]["body"], dict(invoice_id="A-b9", order_no="7001", amount="2"), []
    )
    assert "#7001" in template_reply(CARDS["T19"], [], dict(order_no="7001", tracking="TEST"), "")


@pytest.mark.skipif(not shutil.which("tesseract"), reason="requires OCR runtime")
def test_local_payment_screenshot():
    image = Image.new("RGB", (680, 200), "white")
    ImageDraw.Draw(image).text(
        (35, 60), "Payment successful", font=ImageFont.load_default(size=48), fill="black"
    )
    data = io.BytesIO()
    image.save(data, format="PNG")
    assert proof(data.getvalue())


def test_quick_links_and_renault(monkeypatch):
    from app.services import parts_pricing

    def request(req):
        if req.url.path.endswith("suggest.json"):
            return httpx.Response(
                200, json={"resources": {"results": {"products": [{"handle": "original"}]}}}
            )
        return httpx.Response(200, json={"variants": [{"sku": NUMBER + "_RNKR", "price": 9765}]})

    transport = httpx.MockTransport(request)
    monkeypatch.setattr(parts_pricing, "catalog_articles", lambda _: {"RENAULT": {}})
    assert asyncio.run(site_prices.quick_link(NUMBER, transport=transport)).endswith(
        "/products/original"
    )
    monkeypatch.setattr(parts_pricing, "catalog_articles", lambda _: {"RENAULT": {}, "MOBS": {}})
    assert asyncio.run(site_prices.quick_link(NUMBER, transport=transport)).endswith(
        "search?q=" + NUMBER
    )
    q = {"number": NUMBER, "renault": {"state": "ok", "usd": "60.79"}}
    asyncio.run(site_prices.enrich([q], transport=transport))
    site_prices.select_prices([q])
    assert q["chosen_usd"] == "60.79"
    site_prices.select_prices([q], use_higher_site_price=True)
    assert q["chosen_usd"] == "97.65" and q["site_url"].endswith("/products/original")


def test_mail_already_signed():
    from app.integrations.mail_delivery import reply_message

    signed = "Body\n\nBest regards, TEST CRDI.ONLINE"
    parent = {"signature": "Best regards,\nTEST\nCRDI.ONLINE"}
    result = reply_message(mailbox_id(), mailbox_id(), message_ref(), parent, signed)
    assert result.get_body().get_content().count("Best regards") == 1


def test_multi_price_and_history_vin():
    async def lookup(quotes):
        for q, price in zip(quotes, ("97.65", "10.00", "12.00"), strict=True):
            base = q["mobis"]["price"]["usd"]
            q.update(
                site_usd=price,
                catalog_usd=base,
                chosen_usd=max(base, price, key=float),
                site_url=site_prices.search_url(q["number"]),
            )

    result = draft("9734126100 865112S000 921012S000", kinds=[1, 1, 2], site=lookup, higher=True)
    lines = [line for line in result["text"].splitlines() if line.startswith("•")]
    assert "USD 97.65" in lines[0] and "USD 27.50" in lines[1] and "USD" not in lines[2]
    assert all("https:" not in line for line in lines)
    r = draft(
        "Does " + NUMBER + " fit?",
        general={"facts": ["compatibility"]},
        ctx_update={"identifiers": [{"type": "vins", "value": VIN}]},
    )
    assert codes(r) == ["T77"] and "VIN" in r["manager_note"]


def test_receipt_is_not_a_tracking_request():
    r = draft(
        "Delivery confirmed with thanks.",
        choices=["T53", "T19"],
        general={"facts": ["order_status"]},
    )
    assert codes(r) == ["T53"]
    r = draft(
        "Delivery confirmed with thanks.",
        choices=["T53"],
        general={"facts": ["order_status"]},
        ctx_update={"review_sent": True},
        manual=True,
    )
    assert codes(r) == ["T68"]
    assert codes(draft("Used parts catalogue", choices=["T72"])) == ["T72"]


@pytest.mark.parametrize("target", ["ru", "es", "ar"])
def test_116_protected_amounts_and_durations(target):
    import re

    from app.integrations.openai import AIError
    from app.services.translations import translate_wire
    from tests.paragraph_acceptance import breaks, examples

    source = examples()["T61"]
    adapter = AsyncMock()

    async def translation(_, body, purpose):
        value = body["input"][0]["content"]
        assert "120.50" not in value and "business days" not in value
        return dict(status="completed", output=output({"text": value.replace("\n\n", "\n")}))

    adapter.request.side_effect = translation
    result = asyncio.run(translate_wire(adapter, "test", source, "en", target))
    assert not changed(source, result) and breaks(result) == breaks(source)
    assert changed(source, result.replace("120.50", "120.51"))
    assert changed(source, result.replace("5–15", "5–11"))
    assert changed(source, result.replace("2 ", "3 "))
    assert changed(source, result.replace("USD", "EUR"))

    async def duplicate(_, body, purpose):
        value = body["input"][0]["content"]
        marker = re.search(r"\[\[.*?\]\]", value)[0]
        return dict(status="completed", output=output({"text": value + marker}))

    adapter.request.side_effect = duplicate
    with pytest.raises(AIError):
        asyncio.run(translate_wire(adapter, "test", source, "en", target))
