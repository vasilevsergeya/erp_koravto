"""Small synthetic grammar probes. The order and supplier lookups are isolated."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from app.services import order_status, sales_selection
from app.services.draft_assembly import features
from app.services.sales_drafts import assemble
from tests.selection_acceptance import NUMBERS, OFFER, SINGLE, VIN, scenario
from tests.test_sales_selection import adapter, draft


def with_image(words, **labels):
    cfg, ctx, lookup, _ = scenario({"id": 428, "message": words})
    ctx["block"].insert(0, {"role": "in", "kind": "image", "text": ""})
    ctx["features"] = features(ctx["block"])
    return asyncio.run(assemble(adapter(**labels), cfg, ctx, lookup=lookup))


@pytest.mark.parametrize("fragment", ["see the", "in the", "sent a", "need a", "see attached"])
def test_reference_does_not_read_order(monkeypatch, fragment):
    lookup = AsyncMock(return_value=True)
    monkeypatch.setattr(sales_selection, "photo_in_progress", lookup)
    reply = with_image(fragment + " picture", templates=["T32"], facts=["price"])
    assert list(reply["basis"]["templates"]) == ["T29"]
    lookup.assert_not_awaited()


@pytest.mark.parametrize("labels", [{}, {"templates": ["T09"]}, {"sales_signals": ["new_photo"]}])
def test_request_with_image(monkeypatch, labels):
    lookup = AsyncMock(return_value=False)
    monkeypatch.setattr(sales_selection, "photo_in_progress", lookup)
    words = "image" if labels else "send me " + "a real photo"
    reply = with_image(words, **labels)
    assert list(reply["basis"]["templates"]) == ["T09"]
    lookup.assert_awaited_once()


@pytest.mark.parametrize("modifier", ["urgently", "now", "right now", "today", "all", "painted"])
def test_preference_not_refusal(modifier):
    verb = "want it" if modifier == "painted" else "need them"
    reply, _, _ = draft("do not " + verb + " " + modifier, previous=[SINGLE], sales_signals=["decline"])
    assert reply["reason"] != "declined"


def test_buying_takes_priority():
    prefix = "don't want this" + " one, "
    reply, codes, queried = draft(prefix + "I'll take " + "the first one",
                                  previous=[OFFER], sales_signals=["decline"])
    assert codes == ["T33"] and queried == NUMBERS[:1]
    assert "/products/test-" + NUMBERS[0].lower() in reply["text"]
    assert "Клиент готов заказать" in reply["manager_note"]
    for params, expected in [({"invoice_request": True}, "T42"), ({"sales_signals": ["payment_method"]}, "T49")]:
        assert draft(prefix, previous=[SINGLE], **params)[1] == [expected]


@pytest.mark.parametrize("action, destination", [
    ("I'll buy", "it locally"),
    ("I will buy", "elsewhere"),
    ("I’ll order", "it from another seller"),
    ("I'll buy", "somewhere else"),
    ("I will purchase", "from a local dealer"),
    ("I will buy", "here in my country"),
    ("I'll take", "a pass"),
    ("куплю", "у себя"),
    ("закажу", "в другом месте"),
    ("возьму", "у другого продавца"),
    ("quiero comprar", "en otro lugar"),
    ("سأطلبها", "من بائع آخر"),
])
@pytest.mark.parametrize("signals", [[], ["decline"], ["buy_offer"]])
def test_purchase_elsewhere_never_repeats_offer(action, destination, signals):
    phrase = f"{action} {destination}"
    reply, _, queried = draft(phrase, previous=[SINGLE], sales_signals=signals)
    assert reply["kind"] == "human" and reply["reason"] == "declined"
    assert "T66" in reply["suggestions"] and not queried and not reply["text"]
    reply, codes, queried = draft("thanks, " + phrase, previous=[SINGLE], sales_signals=signals)
    assert codes == ["T66"] and not queried
    assert "Клиент готов заказать" not in reply["manager_note"]


@pytest.mark.parametrize("prefix", ["we bought elsewhere", "I cannot buy locally", "I won't order elsewhere",
                                    "I wanted to buy locally", "не хочу купить у себя"])
def test_order_from_us_after_alternative(prefix):
    reply, codes, queried = draft(prefix + ", now we order from you", previous=[SINGLE])
    assert codes == ["T33"] and queried == NUMBERS[:1] and reply["reason"] != "declined"


@pytest.mark.parametrize("action, seller", [("quiero comprar", "en otra tienda"),
                                            ("хочу заказать", "в соседнем магазине")])
def test_classified_refusal_beats_generic_verb(action, seller):
    reply, _, queried = draft(f"{action} {seller}", previous=[SINGLE], sales_signals=["decline"])
    assert reply["reason"] == "declined" and not queried


@pytest.mark.parametrize("word", ["дорого", "дороговато", "дорогущий", "expensive", "trop cher", "muy caro"])
def test_objection_requires_context(word):
    assert draft(word, previous=[SINGLE, "-", "-", "-"])[0]["reason"] != "price_objection"
    assert draft(word, previous=["available", "-", "-"])[0]["reason"] == "price_objection"
    assert draft(word, sales_signals=["high_price"])[0]["reason"] == "price_objection"


@pytest.mark.parametrize("phrase", ["не дорого", "не дороговато", "not expensive", "cher monsieur",
                                     "cara amiga", "дорогие друзья", "дорогой друг"])
def test_false_objections(phrase):
    assert draft(phrase, previous=[SINGLE])[0]["reason"] != "price_objection"


@pytest.mark.parametrize("phrase", ["without airbag", "w/o air bag", "no airbag", "без подушки безопасности",
                                     "airbag light", "SRS light", "airbag warning", "airbag error"])
def test_airbag_exclusions(phrase):
    assert "T46" not in draft(phrase, sales_signals=["airbag"], templates=["T46"])[1]


@pytest.mark.parametrize("negative", ["не беру", "no quiero comprar"])
def test_negative_purchase_does_not_repeat_offer(negative):
    reply, _, queried = draft(negative, previous=[OFFER], sales_signals=["decline"])
    assert reply["reason"] == "declined" and not queried


def test_photo_direction_and_transport():
    for clause in ["I can send", "I have sent", "do you need"]:
        assert "T09" not in draft(clause + " a real photo")[1]
    assert draft("send me " + "photos of a bumper")[1] == ["T09"]
    assert draft("shipping " + "without airbag", templates=["T54"])[1] == ["T54"]


@pytest.mark.parametrize("prefix", ["", "#", "№", "№#"])
def test_single_order_prefix(prefix):
    assert order_status.manager_number(prefix + "REF") == "№REF"


@pytest.mark.parametrize("history", [False, True])
def test_named_part_lookup_without_price(history):
    ctx = {"identifiers": [{"type": "vins", "value": VIN}]} if history else {}
    words = "radiator" if history else "brake pads " + VIN
    reply, _, _ = draft(words, updates=ctx)
    assert reply["reason"] == "vin_lookup"
    assert draft(words, updates=ctx, facts=["compatibility"])[0]["reason"] == "missing_compatibility"
    assert draft(words + " fit?", updates=ctx)[0]["reason"] == "missing_compatibility"


@pytest.mark.parametrize("prefix, part", [
    ("bonjour cher monsieur, je cherche", "un pare-chocs"),
    ("looking for", "a front bumper"),
    ("ищу", "капот"),
    ("busco", "una puerta"),
    ("looking for", "a bumper with shipping"),
])
def test_body_part_keeps_classification(prefix, part):
    reply, codes, _ = draft(f"{prefix} {part}", templates=["T45"])
    assert codes == ["T45"] and reply["reason"] != "price_objection"


@pytest.mark.parametrize("part", ["door handle", "bumper sensor", "hood bracket", "trunk lid molding",
                                  "fender moulding", "bracket for the front bumper"])
def test_body_accessories_keep_classification(part):
    assert draft("looking for " + part, templates=["T32"])[1] == ["T32"]
    assert "T45" not in draft("can you ship a " + part, templates=["T32"])[1]


def test_transport_with_accessory_and_whole_panel():
    assert "T45" in draft("ship " + "a bumper sensor and a hood")[1]
