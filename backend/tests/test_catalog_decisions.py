"""Owner decisions 26–28. All numbers, orders and recipients are synthetic."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from app.services.draft_assembly import CATALOG_CODES
from app.services.reply_templates import layout
from app.services.supplier_facts import CatalogAnswer, CatalogKind
from tests.sales_acceptance import CARDS, CASES, run_case
from tests.test_sales_script_v32 import decision, output


@pytest.mark.parametrize("case_id", range(65, 78))
def test_new_catalog_scenarios(case_id):
    model = AsyncMock()
    facts = ["price", "supplier_availability"]
    options = []
    if case_id in (65, 72, 73):
        facts.append("shipping_cost")
    if case_id == 74:
        facts = ["shipping_cost", "compatibility"]
    if case_id == 76:
        options = ["T47"]
    if case_id == 77:
        options = ["T54", "T41", "T48", "T49"]
    model.response.return_value = output(decision(
        templates=options, facts=facts, topics=4 if case_id == 77 else 2,
        prohibitions=[57] if case_id == 75 else [],
    ))
    result = asyncio.run(run_case(CASES[case_id - 1], model))
    assert result["pass"], result
    schema = model.response.await_args_list[0].args[3]
    assert not CATALOG_CODES.intersection(schema["properties"]["templates"]["items"].get("enum", []))


@pytest.mark.parametrize("line", [3, 10])
def test_t61_layout_rejects_missing_row_or_phrase(line):
    lines = CARDS["T61"]["body"].splitlines()
    del lines[line]
    with pytest.raises(ValueError, match="шесть"):
        layout("T61", "\n".join(lines))


@pytest.mark.parametrize("case_id,incorrect", [(21, ["T42"]), (65, ["T54"]), (72, ["T54"]), (73, ["T54"])])
def test_invoice_and_personal_freight_quotes(case_id, incorrect):
    model = AsyncMock()
    model.response.return_value = output(decision(
        templates=incorrect, facts=["price"] if case_id == 21 else ["price", "shipping_cost"],
        price_request="price", topics=1 if case_id == 21 else 2,
    ))
    result = asyncio.run(run_case(CASES[case_id - 1], model))
    assert result["pass"], result


def test_shipping_only_with_no_classifier_card_uses_checkout_policy():
    model = AsyncMock()
    model.response.return_value = output(decision(facts=["shipping_cost"]))
    result = asyncio.run(run_case(CASES[7], model))
    assert result["pass"], result


def test_shipping_named_part_without_supplier_inquiry():
    model = AsyncMock()
    model.response.return_value = output(decision(
        templates=["T45"], facts=["supplier_availability"], price_request="price_and_stock",
    ))
    result = asyncio.run(run_case(CASES[24], model))
    assert result["pass"], result


@pytest.mark.parametrize("case", [case for case in CASES if "expected_queries" in case])
def test_classified_price_always_queries_each_part(case):
    model = AsyncMock()
    model.response.return_value = output(decision(price_request="price"))
    result = asyncio.run(run_case(case, model))
    assert result["pass"], result


@pytest.mark.parametrize("wording,expected", [
    ("How much is shipping to Chile?", True),
    ("Please tell us how much shipping to Chile is", True),
    ("How much is shipping to the US?", False),
    ("How much is shipping to the U.S.?", False),
])
def test_shipping_cost_country_abbreviation(wording, expected):
    model = AsyncMock()
    model.response.return_value = output(decision(facts=["shipping_cost"]))
    case = {**CASES[7], "message": wording}
    result = asyncio.run(run_case(case, model))
    assert ("T54" in result["templates"]) == expected


def test_supplier_note_keeps_whole_numbers_and_counts_the_rest():
    from app.services.catalog_notes import supplier_note

    numbers = [f"SX{n:010}" for n in range(18)]
    note = supplier_note(numbers, 100)
    shown, suffix = note.removeprefix("Нет у дилеров, запросить поставщиков: ").split(" (ещё ")
    assert len(note) <= 100
    assert shown.split(", ") == numbers[:len(shown.split(", "))]
    assert int(suffix[:-1]) == len(numbers) - len(shown.split(", "))
    assert supplier_note(numbers[:2], 100) == supplier_note(numbers[:2])


@pytest.mark.parametrize("name,glass", [
    ("GLASS ASSY-WINDSHIELD", True), ("SEAL-WINDSHIELD GLASS", False),
    ("CHANNEL ASSY-DOOR GLASS", False), ("GUIDE-WINDSCREEN", False),
])
def test_catalog_name_suggests_only_glass_parts(name, glass):
    from app.services.draft_assembly import Decision, features, select_reply
    from app.services.ai_config import AIConfig

    part = CatalogAnswer("SX10000001", CatalogKind.AVAILABLE, "27.50", name)
    f = features([{"text": part.number, "kind": "text"}])
    result = select_reply(Decision(**decision()), f, CARDS, {}, [part], {}, "", AIConfig())
    assert ("T47" in result["templates"]) == glass
