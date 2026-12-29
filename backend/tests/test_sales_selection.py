"""Selection, history guards and versioned cards. No deliveries or external services."""

import asyncio
import os
from unittest.mock import AsyncMock

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import QuickReply
from app.services.catalog_jobs import CatalogPending
from app.services.sales_drafts import assemble
from app.services.sales_selection import MESSAGES, offer_history
from app.template_data.editions_0041 import NEW_CARDS
from app.template_data.market_replies import _current, market_cards
from tests.isolated_database import isolated_database
from tests.selection_acceptance import (
    BAGS,
    CASES,
    NUMBERS,
    OFFER,
    PAD,
    SINGLE,
    VIN,
    check,
    scenario,
)
from tests.test_sales_script_v32 import decision, output


def adapter(**labels):
    mock = AsyncMock()
    mock.response.side_effect = [
        output(decision(**labels)),
        output(dict(introduction="Here are the requested unit prices.",
                    availability="The part is available from our suppliers in Korea.",
                    confirm="Please confirm whether you would like to order.")
               if labels.get("language") == "fr" else {"paragraphs": ["Thank you for the details."]}),
    ]
    return mock


@pytest.mark.parametrize("case", CASES, ids=[str(c["id"]) for c in CASES])
def test_selection(case):
    i = case["id"]
    labels = {
        401: {"templates": ["T32"], "no_reply": True},
        402: {"templates": ["T32"]},
        403: {"prohibitions": [56]},
        404: {"topics": 2, "templates": ["T32"], "uncovered_topic": "Цена камеры"},
        405: {"templates": ["T49"], "topics": 2},
        406: {"templates": ["T49"]},
        410: {"templates": ["T09"]},
        413: {"templates": ["T86", "T32"]},
        414: {"templates": ["T86"]},
        415: {"templates": ["T32"]},
        416: {"templates": ["T87"], "language": "fr", "facts": ["price"]},
        417: {"templates": ["T10", "T46", "T41"], "facts": ["price", "shipping_cost"]},
        419: {"templates": ["T46"]},
        420: {"templates": ["T41", "T49", "T54"], "part_kinds": ["other"]},
        421: {"facts": ["compatibility"]},
        422: {"sales_signals": ["decline", "thanks"]},
    }.get(i, {})
    cfg, ctx, lookup, queried = scenario(case)
    reply = asyncio.run(assemble(adapter(**labels), cfg, ctx, lookup=lookup))
    assert check(i, reply, queried), (reply, queried)
    if reply["reason"] in MESSAGES:
        assert reply["manager_note"] == MESSAGES[reply["reason"]]
        if i == 420:
            assert reply["human_reason"] == "Подбор по VIN: номера детали нет"


def draft(body, *, previous=(), updates=None, **labels):
    cfg, ctx, lookup, queried = scenario({"id": 428, "message": body})
    ctx.update(previous=[{"role": "out", "text": t} for t in previous], **(updates or {}))
    reply = asyncio.run(assemble(adapter(**labels), cfg, ctx, lookup=lookup))
    return reply, list(reply["basis"]["templates"]), queried


def test_offer_evidence_and_positions():
    assert offer_history([SINGLE])[0] == {NUMBERS[0]: "15.00"}
    assert offer_history(["https://example.invalid/test/1234567890 USD 4"])[0] == {}
    assert offer_history(["ok", "ok", "ok", OFFER])[0] == {}
    for body, expected in [
        ("I'll buy item 2", NUMBERS[1:2]),
        ("I'll take items 2 and 8", NUMBERS),
        ("I want to order them", NUMBERS),
        ("I'll take " + NUMBERS[2], NUMBERS[2:]),
    ]:
        _, _, queried = draft(body, previous=[OFFER, "Yes", "Hello"])
        assert queried == expected
    assert draft("I want to order", previous=[OFFER, SINGLE])[2] == NUMBERS[:1]
    assert draft("I want to order", templates=["T32"], previous=[OFFER, "a", "b", "c"])[1] == ["T32"]
    assert draft("Can I pay by card?", previous=[OFFER])[1:] == (["T49"], [])


def test_durable_offer_recheck_uses_server_numbers():
    cfg, ctx, _, _ = scenario(CASES[4])
    ctx["_defer_catalog"] = True
    with pytest.raises(CatalogPending) as wait:
        asyncio.run(assemble(adapter(parts=["SX00000099"]), cfg, ctx))
    assert wait.value.job["numbers"] == NUMBERS[:2] and ctx["features"]["parts"] == []


def test_photo_guards():
    assert draft("Please send photos and a price for " + PAD)[1] == ["T33", "T09"]
    assert "T09" not in draft("Can I see photos of a used part?", templates=["T09"])[1]
    for terminal in ({"cancelled": True}, {"fully_returned": True}, {"status": "Отправлен"}):
        updates = {"orders": {"clients": [{"orders": [terminal]}]}}
        assert draft("Send me photos before I order", updates=updates)[1] == ["T09"]


@pytest.mark.parametrize("make", ["Hyundai", "Kia", "Genesis", "KGM", "SsangYong", "GM Korea", "Chevrolet", "Daewoo"])
def test_korean_makes(make):
    assert "T86" not in draft(f"I need spare parts for {make}", templates=["T86", "T32"])[1]


def test_wholesale_equipment_and_renault():
    assert draft("I buy VW parts wholesale", templates=["T51", "T86"])[1] == ["T51"]
    assert draft("VW wholesale price list", templates=["T86"])[0]["reason"] == "rule_57"
    assert draft("A pump for a Doosan excavator", templates=["T86"])[0]["reason"] == "korean_equipment"
    assert draft("I need a gearbox for Renault Samsung QM6", templates=["T87"])[0]["reason"] == "unit_supply_check"
    assert draft("Un phare pour ma SM5", templates=["T32"])[1] == ["T87"]


def test_no_airbag_price_or_false_exclusions():
    assert draft("مطلوب وسادة هوائية")[1] == ["T46"]
    assert draft("Нужна подушка безопасности")[1] == ["T46"]
    assert draft("Airbag module please")[1] == ["T46"]
    for part in ("control unit", "sensor", "clock spring"):
        assert "T46" not in draft(f"Can you ship the airbag {part}?", templates=["T46"])[1]
    local = {PAD: [{"name": "AIR BAG ASSY", "type": "MOBS"}]}
    assert draft(PAD, updates={"part_catalog": local})[1] == ["T46"]
    reply, _, _ = draft(f"{PAD} {BAGS[0]} {BAGS[1]}", facts=["price"])
    assert all(f["number"] == PAD for f in reply["basis"]["facts"])


def test_vin_from_recent_history_and_exceptions():
    context = {"identifiers": [{"type": "vins", "value": VIN}]}
    r, _, _ = draft("Precio del amortiguador?", sales_signals=["named_part_price"], updates=context)
    assert r["reason"] == "vin_lookup"
    assert draft("Can I pay by card?", updates=context)[1] == ["T49"]
    assert draft("Thanks", updates=context, no_reply=True)[0]["kind"] == "no_reply"
    assert draft("Used part price https://korean.parts/p/global/products/test", updates=context,
                 facts=["price"], part_kinds=["other"])[0]["reason"] != "vin_lookup"


@pytest.mark.skipif(os.getenv("CRM_INTEGRATION_TEST") != "1", reason="isolated PostgreSQL")
def test_selection_rollback_and_editor_visibility():
    with isolated_database(), SessionLocal() as db:
        cfg = Config("alembic.ini")
        cfg.attributes["connection"] = db.connection()

        def template(code):
            row = db.scalar(select(QuickReply).where(QuickReply.template_code == code))
            return _current(db, row).snapshot if row else None

        for _ in range(2):
            current = template("T09")
            assert current["mode"] == "base"
            assert not set(NEW_CARDS).intersection(c["code"] for c in market_cards(db).values())
            for code, data in NEW_CARDS.items():
                assert template(code) == {**data, "code": code}
            command.downgrade(cfg, "0040_reply_safety")
            db.expire_all()
            assert not any(template(k) for k in NEW_CARDS)
            assert template("T09") == {**current, "mode": "manual"}
            assert template("T88")["mode"] == "manual"
            command.upgrade(cfg, "0041_selection")
            db.expire_all()


def test_shipping_only_and_payment_timing_stay_distinct():
    assert draft("Can I pay for the parts now and choose shipping later?",
                 templates=["T16"])[1] == ["T16"]
    assert draft("How much is shipping to Peru for struts 54650-F2020 and 54651-F2020?",
                 templates=["T43"], facts=["shipping_cost"])[1:] == (["T43"], [])


def test_list_indices_keep_unpriced_rows():
    offer = f"• {NUMBERS[0]} — currently unavailable\n• {NUMBERS[1]} — USD 20.00"
    assert draft("I'll take item 2", previous=[offer])[2] == NUMBERS[1:2]
