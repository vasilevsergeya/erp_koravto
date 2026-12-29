"""Section 8.3. Synthetic conversations, local catalog and translation doubles."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from app.services.ai_config import AIConfig
from app.services.reply_composition import choose_templates, combined_text
from app.services.sales_drafts import assemble
from app.services.translation_values import changed
from app.services.translations import translate_wire
from tests.sales_acceptance import CARDS, fixture
from tests.test_sales_script_v32 import decision, output

NUMBER = "SX00000001"
SECOND = "SX00000002"


def draft(message, choices, *, price=False, uncovered="", settings=None, cards=None):
    cfg, ctx, lookup, _ = fixture({"id": 451, "message": message})
    if cards:
        ctx["cards"] = {**ctx["cards"], **cards}

    async def website(quotes):
        for quote in quotes:
            quote.update(site_url="https://crdi.online/products/" + quote["number"], site_usd="27.50")

    model = AsyncMock()
    model.response.return_value = output(decision(
        templates=choices, facts=["price"] if price else [],
        topics=len(choices) + int(price) + int(bool(uncovered)), uncovered_topic=uncovered,
    ))
    result = asyncio.run(assemble(model, settings or cfg, ctx, lookup=lookup, site_lookup=website))
    assert model.response.await_count == 1
    assert model.response.await_args.kwargs["purpose"] == "classification"
    return result


def combined(reply, *codes):
    assert reply["kind"] == "template" and not reply.get("options")
    assert reply["basis"]["combined_codes"] == list(codes)
    assert reply["basis"]["templates"] == {code: CARDS[code]["version"] for code in codes}
    assert all(reply["basis"]["template_titles"][code] for code in codes)
    assert reply["text"].count("Hello!") == 1
    assert "\n\n\n" not in reply["text"]
    return reply["text"]


def test_451_list_timing_and_weight():
    r = draft(f"Prices for {NUMBER} and {SECOND}? Delivery time? Weight?", ["T41", "T15"], price=True)
    body = combined(r, "T61", "T41", "T15")
    assert body.index(NUMBER) < body.index(SECOND) < body.index("The total time") < body.index("packed weight")
    assert "We order available parts" not in body
    assert body.count("USD 27.50") == 2
    assert "using the links above" in body
    rows = body.split("\n\n")[2].splitlines()
    for i, number in enumerate((NUMBER, SECOND)):
        assert rows[i * 2].startswith("• " + number)
        assert rows[i * 2 + 1] == "https://crdi.online/products/" + number


@pytest.mark.parametrize("vin,code", [("", "T33"), ("X" * 14 + "999", "T77")])
def test_452_price_timing_and_cost(vin, code):
    r = draft(f"Price for {NUMBER} {vin}? Delivery time? Shipping cost?", ["T41", "T54"], price=True)
    body = combined(r, code, "T41", "T54")
    assert "We order the part from our suppliers" not in body
    assert body.index(NUMBER) < body.index("The total time") < body.index("You can see the shipping cost before")
    assert body.count("5–15 business days") == 1
    assert "USD 27.50" in body


def test_453_duties_and_delivery_keep_approved_content():
    body = combined(draft("Duties? Shipping cost?", ["T48", "T54"]), "T48", "T54")
    assert body == CARDS["T48"]["body"].rstrip() + "\n\n" + CARDS["T54"]["body"].split("\n\n", 1)[1]
    parts = [
        {"code": "T48", "text": "Hello!\n\nThank you for asking.\n\nFirst.\n\nShared."},
        {"code": "T54", "text": "Hello A B C D!\n\nThank you for the request.\n\nSecond.\n\nShared."},
        {"code": "T15", "text": "Hello!\n\nThank you for asking. This detail must stay."},
    ]
    assert combined_text(parts) == (
        "Hello!\n\nThank you for asking.\n\nFirst.\n\nShared.\n\nSecond.\n\n"
        "Thank you for asking. This detail must stay.\n"
    )


def test_454_data_request_priority_and_courtesy():
    body = combined(draft("Will this fit? Shipping cost?", ["T32", "T36", "T54"]), "T36", "T54")
    assert "17 characters" in body
    for i, code in enumerate(("T36", "T58", "T35", "T29", "T32")):
        choices = ["T32", "T29", "T35", "T58", "T36"][:5-i]
        assert choose_templates(["T64", *choices, "T71", "T54"]) == ([code, "T54"], [])


def test_455_priority_payment_data_then_customer_order():
    r = draft("When do you ship? Payment sent.", ["T41", "T70"])
    body = combined(r, "T70", "T41")
    lead, closing = CARDS["T70"]["body"].strip().rsplit("\n\n", 1)
    assert body.startswith(lead) and body.strip().endswith(closing)
    assert body.count(closing) == 1
    assert "manager_note" in r and r["manager_note"] not in body
    assert choose_templates(["T41", "T84", "T33", "T70", "T54"]) == (
        ["T70", "T33", "T84"], ["T41", "T54"]
    )
    assert choose_templates(["T41", "T99", "T48"], "T99") == (["T99", "T41", "T48"], [])


def test_order_data_precedes_non_data_templates(monkeypatch):
    cfg, ctx, lookup, _ = fixture({"id": 455, "message": "Delivery time? Tracking number?"})
    model = AsyncMock()
    model.response.return_value = output(decision(
        templates=["T41", "T19"], topics=2, facts=["tracking"],
    ))
    facts = {"order_no": "999998", "tracking": "TESTTRACK99", "at": "2026-12-01T00:00:00Z"}
    monkeypatch.setattr("app.services.sales_drafts.resolve", AsyncMock(return_value=(facts, "", "", {})))
    reply = asyncio.run(assemble(model, cfg, ctx, lookup=lookup))
    body = combined(reply, "T19")
    assert "TESTTRACK99" in body and "The total time" not in body
    assert reply["suggestions"] == ["T41"]
    assert body.count("#999998") == 1


def test_456_partial_answer_is_a_normal_draft():
    topic = "Вопрос о самовывозе"
    result = draft("Duties? Can I collect it?", ["T48"], uncovered=topic)
    assert combined(result, "T48") == CARDS["T48"]["body"]
    assert result["uncovered"] == topic and topic not in result["text"]
    quote = draft(f"Price for {NUMBER}? Can I collect it?", [], price=True, uncovered=topic)
    assert quote["kind"] == "template" and quote["uncovered"] == topic
    assert "USD 27.50" in quote["text"] and topic not in quote["text"]


def test_457_keep_three_without_catalog_and_suggest_the_rest():
    r = draft("Weight? Shipping cost? Duties? Delivery time?", ["T15", "T54", "T48", "T41"])
    body = combined(r, "T15", "T54", "T48")
    assert r["suggestions"] == ["T41"] and r["basis"]["template_titles"]["T41"]
    assert "The total time" not in body


def test_keep_preparation_if_timing_is_only_a_suggestion():
    r = draft(f"Price for {NUMBER}? Weight? Duties? Delivery time?", ["T15", "T48", "T41"], price=True)
    assert "We order the part from our suppliers" in combined(r, "T33", "T15", "T48")
    assert r["suggestions"] == ["T41"]


@pytest.mark.parametrize("blocked", ["[PRICE]", "guaranteed"])
def test_verify_the_whole_draft_before_returning_any_text(blocked):
    card = {**CARDS["T54"], "body": "Hello!\n\n" + blocked}
    r = draft("Duties? Shipping?", ["T48", "T54"], cards={"T54": card})
    assert r["kind"] == "human" and not r["text"] and not r.get("options")
    assert r["reason"] == "unfilled_or_forbidden"


def test_460_translation_preserves_combined_values():
    reply = draft(f"Price for {NUMBER}? Delivery time? Weight?", ["T41", "T15"], price=True)
    source = combined(reply, "T33", "T41", "T15")

    async def translate(_, request, purpose):
        assert purpose == "translation"
        text = request["input"][0]["content"].replace("Hello!", "Здравствуйте!").replace(
            "Price:", "Цена:"
        ).replace("15 business days", "15 рабочих дней")
        return {"status": "completed", "output": output({"text": text})}

    adapter = AsyncMock()
    adapter.request.side_effect = translate
    translated = asyncio.run(translate_wire(adapter, "test", source, "en", "ru"))
    assert "5–15 рабочих дней" in translated and "Цена:" in translated
    assert not changed(source, translated)
    assert changed(source, translated.replace("27.50", "30.00"))
    assert changed(source, translated.replace(NUMBER, SECOND))


def test_461_switch_restores_options_including_partial_and_legacy_limit():
    assert AIConfig().combine_templates
    cfg = AIConfig(combine_templates=False)
    for choices, topic in [(["T48", "T54"], ""), (["T48"], "Самовывоз")]:
        result = draft("Duties? Delivery?", choices, uncovered=topic, settings=cfg)
        assert result["kind"] == "options" and not result["text"]
        assert result["options"] == [{"code": c, "text": CARDS[c]["body"]} for c in choices]
        assert result["uncovered"] == topic and "combined_codes" not in result["basis"]
    many = draft("Multiple questions?", ["T15", "T48", "T54", "T41"], settings=cfg)
    assert many["kind"] == "human" and many["reason"] == "too_many_templates"


def test_only_courtesies_keep_the_first_and_suggest_the_rest():
    assert choose_templates(["T66", "T65", "T66", "T64"]) == (["T66"], ["T65", "T64"])
    assert choose_templates(["T41", "T15", "T19", "T54", "T48"]) == (
        ["T19", "T15", "T54"], ["T41", "T48"]
    )


@pytest.mark.parametrize("code", ["T19", "T70"])
def test_closing_follows_other_topics(code):
    cards = [{"code": c, "text": CARDS[c]["body"]} for c in [code, "T15"]]
    result = combined_text(cards)
    closing = cards[0]["text"].strip().split("\n\n")[-1]
    assert closing.startswith("Thank you for your patience")
    assert result.strip().endswith(closing) and result.count(closing) == 1
