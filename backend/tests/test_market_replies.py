"""Cases 193–230. All inputs, supplier lookups and model responses are synthetic."""

import asyncio
import os
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import phonenumbers
import pytest

from app.core.db import SessionLocal
from app.models import AIDraft, Conversation, Message, now, uid
from app.services.ai_config import AIConfig
from app.services.market_country import explicit_drive, market_customer
from app.services.market_rules import recent_sent
from app.services.sales_drafts import assemble
from app.template_data.market_replies import MARKET_REPLIES
from tests.isolated_database import isolated_database
from tests.sales_acceptance import fixture
from tests.site_acceptance import FORM, USED
from tests.test_sales_script_v32 import decision, output

GEARBOX = "XT00100001"
FILTER = "XF00200002"
LAMP = "XL00300003"
DASH = "XD00400004"
RACK = "XR00500005"
ARM = "XA00600006"
FRAME = "XS00700007"
PRICE = "4812.56"
NAMES = {
    GEARBOX: "ATA & TQ/CONV ASSY",
    FILTER: "FILTER ASSY-ENGINE OIL",
    LAMP: "LAMP ASSY-HEAD",
    DASH: "CRASH PAD ASSY-MAIN",
    RACK: "GEAR ASSY-STEERING",
    ARM: "ARM ASSY-FR LOWER",
    FRAME: "CROSSMEMBER COMPL-FR",
}
# Deliberately different from any expected production sequence.
CARDS = {
    key: {**data, "code": f"T{index}", "version": 1}
    for index, (key, data) in enumerate(MARKET_REPLIES.items(), start=901)
}
UNITS = CARDS["units"]["code"]
MARKET = "Please note that the dashboard (crash pad)"
RHD = "Please note that vehicles in South Korea"


def draft(
    body, *, country="DE", partner=False, cfg=None, labels=None, supplier=None, source="MOBS",
    customer=None, sent=None, cards=None, previous=(), language="en",
):
    spec = {"id": 193, "message": body}
    if supplier:
        spec["supplier_kinds"] = supplier
    defaults, ctx, lookup, _ = fixture(spec)
    cards = cards or CARDS
    catalog = {
        n: [{"type": source, "name": NAMES[n], "price": PRICE if n == GEARBOX else "27.50"}]
        for n in ctx["features"]["parts"] if n in NAMES
    }
    ctx.update(
        market_cards=cards,
        cards={**ctx["cards"], UNITS: cards["units"]},
        market_customer=customer or {
            "country": country,
            "source": "по коду телефона" if country else "",
            "drive": explicit_drive([body]),
            "partner": partner,
        },
        market_sent=sent or {},
        part_catalog=catalog,
        previous=list(previous),
        client_language=language,
    )

    async def lookup_test(numbers, formula):
        quotes = await lookup(numbers, formula)
        for quote in quotes:
            n = quote["number"]
            if n in NAMES:
                quote["mobis"]["price"]["name"] = NAMES[n]
            elif quote.get("renault", {}).get("state") == "not_found":
                # The shared fixture otherwise gives even a missing SKU a local MOBS row.
                quote["catalog_member"] = False
                quote["mobs_catalog"] = {"found": False}
                quote["mobis"]["price"]["name"] = ""
            if n == GEARBOX:
                quote["mobis"]["price"]["usd"] = PRICE
        return quotes

    model = AsyncMock()
    model.response.side_effect = [
        output(decision(language=language, **(labels or {}))),
        output({"paragraphs": ["Please send more details."]}),
    ]
    reply = asyncio.run(assemble(model, cfg or defaults, ctx, lookup=lookup_test))
    assert PRICE not in repr(model.response.await_args_list)
    assert PRICE not in reply["text"] and PRICE not in str(reply.get("options", []))
    return reply


def added(reply):
    return reply["basis"].get("market_added", [])


def no_warning(reply):
    assert not added(reply)
    assert RHD not in reply["text"] and MARKET not in reply["text"]
    assert not reply.get("manager_note")


def retail(reply):
    assert reply["kind"] == "template" and UNITS in reply["basis"]["templates"]
    assert reply["text"].strip() == CARDS["units"]["body"].strip()
    assert "USD" not in reply["text"] and "https:" not in reply["text"]
    assert not reply.get("options") and reply["manager_note"]


@pytest.mark.parametrize(
    ("body", "code"),
    [(FORM, "T71"), (USED, "T72"), (FORM + " " + FILTER, "T33")],
    ids=["193", "194", "195"],
)
def test_empty_and_filled_forms(body, code):
    r = draft(body)
    assert r["kind"] == "template" and list(r["basis"]["templates"]) == [code]
    if code == "T33":
        assert "USD" in r["text"] and FILTER in r["text"]


@pytest.mark.parametrize("kind", [3, 1], ids=["196", "197"])
def test_transmission_overrides_catalog_price(kind):
    r = draft(GEARBOX, supplier=[kind], labels={"facts": ["price"]})
    retail(r)
    for detail in (PRICE, GEARBOX, NAMES[GEARBOX]):
        assert detail in r["manager_note"]


@pytest.mark.parametrize(
    ("language", "body"),
    [
        ("en", "Do you have a used engine for Sorento 2015?"),
        ("ru", "Есть ли б/у двигатель для Sorento 2015?"),
        ("es", "¿Tienen un motor usado para Sorento 2015?"),
        ("fr", "Avez-vous un moteur d'occasion pour Sorento 2015 ?"),
        ("ar", "هل لديكم محرك مستعمل لسورينتو 2015؟"),
    ],
    ids=["198", "199-ru", "199-es", "199-fr", "199-ar"],
)
def test_engine_in_customer_words(language, body):
    retail(draft(body, language=language, labels={"templates": ["T72"]}))


@pytest.mark.parametrize(
    "body",
    ["Gearbox for SsangYong Rexton", "Engine for Chevrolet Cruze", "moteur Renault Samsung SM5"],
    ids=["200", "201-Chevrolet", "201-Renault"],
)
def test_unit_supply_check_overrides_classifier(body):
    r = draft(body, labels={"templates": [UNITS]})
    assert (r["kind"], r["reason"]) == ("human", "unit_supply_check")
    assert not r["text"] and r["manager_note"]


def test_202_renault_catalog():
    r = draft(GEARBOX, source="RENAULT")
    assert (r["kind"], r["reason"]) == ("human", "unit_supply_check")
    assert PRICE in r["manager_note"] and not r["text"]


@pytest.mark.parametrize(
    "body",
    ["We need a full container of used engines", "FCL used engines",
     "wholesale gearboxes", "Двигатели оптом", "Bulk engines"],
)
def test_203_wholesale(body):
    r = draft(body, labels={"templates": [UNITS], "prohibitions": [57]})
    assert (r["kind"], r["reason"]) == ("human", "unit_wholesale")
    assert r["manager_note"] and not r["text"]


def test_204_partner():
    r = draft("Engine for Hyundai", partner=True)
    assert (r["kind"], r["reason"]) == ("human", "unit_wholesale")


def test_205_mixed_parts():
    r = draft(f"{GEARBOX} {FILTER} {LAMP}")
    assert (r["kind"], r["reason"]) == ("human", "unit_mixed")
    assert UNITS in r["suggestions"] and PRICE in r["manager_note"]
    assert not r["text"] and not r.get("options")


@pytest.mark.parametrize(
    "body",
    ["Cylinder head", "injectors", "valve body", "clutch kit", "engine mount", "turbocharger"],
)
def test_206_individual_components(body):
    r = draft(body, labels={"templates": ["T32"]})
    assert r["kind"] == "template" and "T32" in r["basis"]["templates"]
    assert UNITS not in r["basis"]["templates"]


def test_207_engine_oil_filter():
    r = draft(FILTER)
    assert "T33" in r["basis"]["templates"] and "USD" in r["text"]


@pytest.mark.parametrize("choices", [[], ["T41", "T43"]])
def test_208_aggregate_cannot_leak_into_generated_or_alternative_text(choices):
    r = draft(
        f"Price for {GEARBOX}? How long does shipping take?",
        labels={"templates": choices, "facts": ["price"], "topics": 2, "mixed_unit": True},
    )
    assert r["reason"] == "unit_mixed" and PRICE in r["manager_note"]
    assert not r["text"] and not r.get("options")


def test_209_headlamp_gb():
    r = draft(LAMP, country="GB")
    assert "T33" in r["basis"]["templates"] and added(r) == ["rhd"]
    assert r["text"].count(RHD) == 1
    assert all(value in r["manager_note"] for value in ("GB", "по коду телефона", LAMP))


def test_210_headlamp_de():
    no_warning(draft(LAMP, country="DE"))


def test_211_dashboard_us():
    r = draft(DASH, country="US")
    assert added(r) == ["market"] and MARKET in r["text"] and RHD not in r["text"]


def test_212_dashboard_au():
    r = draft(DASH, country="AU")
    assert added(r) == ["market", "rhd"]
    assert r["text"].index(MARKET) < r["text"].index(RHD)
    assert r["text"].count("Before ordering, please check") == 1
    assert r["text"].count("Hello!") == 1


def test_213_number_for_affected_item_only():
    r = draft(f"{FILTER} {RACK} {ARM}", country="ZA")
    assert "T61" in r["basis"]["templates"] and r["text"].count(RHD) == 1
    line = r["text"].split(RHD)[0].strip().splitlines()[-1]
    assert RACK in line and FILTER not in line and ARM not in line


def test_214_unknown_number_uses_configured_prefix():
    cfg = AIConfig()
    group = next(g for g in cfg.part_groups if g.key == "headlights")
    group.prefixes.append("XL003")
    r = draft("XL00399999", cfg=cfg, country="CY", supplier=[5])
    assert "T62" in r["basis"]["templates"] and RHD in r["text"]
    group.prefixes.append(FILTER[:5])
    no_warning(draft(FILTER, cfg=cfg, country="CY"))


@pytest.mark.parametrize(
    "body",
    ["Steering rack for Santa Fe", "Рулевая рейка для Santa Fe",
     "Cremallera de dirección para Santa Fe", "Crémaillère de direction pour Santa Fe"],
    ids=["215", "216-ru", "216-es", "216-fr"],
)
def test_steering_by_words(body):
    r = draft(body, country="MU", labels={"templates": ["T32"]})
    assert "T32" in r["basis"]["templates"] and RHD in r["text"]
    assert added(r) == ["rhd"] and "MU" in r["manager_note"]


def test_217_lhd_declaration():
    r = draft("Steering rack for my left-hand drive car", country="GB", labels={"templates": ["T32"]})
    no_warning(r)


def test_218_rhd_declaration():
    r = draft("Steering rack for my RHD car", country="DE", labels={"templates": ["T32"]})
    assert RHD in r["text"] and added(r) == ["rhd"]


def test_219_address_beats_phone():
    phone = phonenumbers.format_number(
        phonenumbers.example_number("US"), phonenumbers.PhoneNumberFormat.E164
    )
    customer = market_customer(
        SimpleNamespace(phone=phone), None, [], AIConfig(),
        snapshot={"status": "matched", "clients": [{"Default_address_country": "Japan"}]},
    )
    r = draft(LAMP, customer=customer)
    assert RHD in r["text"] and "JP" in r["manager_note"] and "1С" in r["manager_note"]


def test_220_unknown_country():
    no_warning(draft(LAMP, country=""))


@pytest.mark.parametrize(
    ("labels", "kind"),
    [({"templates": ["T32", "T41"], "topics": 2}, "template"),
     ({"facts": ["warehouse_stock"]}, "human")],
)
def test_221_manager_only(labels, kind):
    r = draft("Steering rack for my car", country="GB", labels=labels)
    assert r["kind"] == kind and "GB" in r["manager_note"] and not added(r)
    assert RHD not in r["text"] and RHD not in str(r.get("options", []))


@pytest.mark.skipif(os.getenv("CRM_INTEGRATION_TEST") != "1", reason="isolated PostgreSQL")
def test_222_223_deduplicate_by_delivery_not_translated_text():
    with isolated_database(), SessionLocal() as db:
        for age, status, option in [
            (10, "sent", None), (40, "sent", None), (10, "failed", None), (10, "sent", "T41"),
        ]:
            at = now() - timedelta(days=age)
            day = at.astimezone(ZoneInfo("Asia/Seoul")).date().isoformat()
            chat = Conversation(channel_id=uid(), chat_id=uid())
            db.add(chat)
            db.flush()
            inbound = Message(
                conversation_id=chat.id, channel_id=chat.channel_id, external_id=uid(),
                direction="in", author_type="customer", created_at=at, body="Test inquiry",
            )
            delivered = Message(
                conversation_id=chat.id, channel_id=chat.channel_id, external_id=uid(),
                direction="out", author_type="user", status=status, created_at=at,
                sent_at=at if status == "sent" else None, body="Texte traduit.",
            )
            db.add_all([inbound, delivered])
            db.flush()
            db.add(AIDraft(
                conversation_id=chat.id, inbound_id=inbound.id, message_id=delivered.id,
                state="ready", decision="sent", created_at=at, decided_at=at,
                policy={"kind": "generate" if option else "template", "basis": {"market_added": ["rhd"]}},
                decision_input={"option_code": option},
            ))
            db.flush()
            sent = recent_sent(db, chat.id)
            r = draft(LAMP, country="GB", sent=sent)
            if status == "sent" and age == 10 and not option:
                assert sent == {"rhd": day}
                assert RHD not in r["text"] and not added(r)
                assert day in r["manager_note"] and "уже отправлен" in r["manager_note"].lower()
            else:
                assert sent == {} and RHD in r["text"]


def test_224_no_warning_for_filter():
    no_warning(draft(FILTER, country="GB"))


def test_225_no_warning_for_suspension_arm():
    no_warning(draft(ARM, country="AU"))


def test_226_subframe():
    r = draft(FRAME, country="AU")
    assert RHD in r["text"] and added(r) == ["rhd"]


def test_227_warning_disabled():
    no_warning(draft(DASH, country="AU", cfg=AIConfig(market_enabled=False)))


def test_228_latest_template_text():
    cards = {
        **CARDS,
        "market_rhd": {**CARDS["market_rhd"], "version": 2, "body": "Hello!\n\nEdited notice.\n"},
    }
    r = draft(LAMP, country="GB", cards=cards)
    assert r["text"].strip().endswith("Edited notice.")
    assert r["text"].count("Hello!") == 1 and RHD not in r["text"]


def test_229_previous_part_not_a_payment_topic():
    previous = [{"role": "in", "kind": "text", "text": "Headlight " + LAMP}]
    r = draft("I paid.", country="GB", previous=previous, labels={"payment_reported": True})
    assert list(r["basis"]["templates"]) == ["T70"]
    assert RHD not in r["text"] and not added(r)


def test_230_new_country_in_settings():
    cfg = AIConfig()
    cfg.rhd_countries.append("DE")
    assert RHD in draft(LAMP, country="DE", cfg=cfg)["text"]


def test_model_identifies_part_and_cannot_rewrite_notice():
    r = draft(
        "ステアリングラックを探しています", country="JP", language="ja",
        labels={"part_kinds": ["steering"]},
    )
    notice = CARDS["market_rhd"]["body"].split("\n\n", 1)[1].strip()
    assert r["language"] == "en" and r["client_language"] == "ja"
    assert r["kind"] == "generate" and "Please send more details." in r["text"]
    assert r["text"].strip().endswith(notice) and added(r) == ["rhd"]


def test_unit_prefix_does_not_override_a_known_filter():
    cfg = AIConfig()
    cfg.unit_prefixes.append("ZX123")
    retail(draft("ZX12312345", cfg=cfg, supplier=[5]))
    cfg.unit_prefixes.append(FILTER[:5])
    assert "T33" in draft(FILTER, cfg=cfg)["basis"]["templates"]

@pytest.mark.parametrize("body", [
    "starter motor", "engine air filter", "transmission clutch kit",
    "hydraulic valve body for automatic transmission", "headlight bulb",
])
@pytest.mark.parametrize("kinds", [[], ["other"]])
def test_component_is_not_its_parent_assembly(body, kinds):
    reply = draft(body, country="GB", labels={"part_kinds": kinds, "templates": ["T32"]})
    no_warning(reply)
    assert list(reply["basis"]["templates"]) == ["T32"]


def test_wiper_motor_and_dashboard_cover_do_not_trigger_whole_assembly_rules():
    r = draft("Windshield wiper motor", country="GB", labels={"templates": ["T32"]})
    assert added(r) == ["rhd"]
    r = draft("Dashboard cover", country="AU", labels={"templates": ["T32"]})
    assert added(r) == ["rhd"]
