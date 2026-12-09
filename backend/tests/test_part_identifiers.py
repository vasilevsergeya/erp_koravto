import asyncio
from unittest.mock import AsyncMock

import pytest

from app.services.draft_assembly import features
from app.services.sales_drafts import assemble
from tests.sales_acceptance import CASES, fixture
from tests.test_sales_script_v32 import decision, output


@pytest.mark.parametrize("wording,part,uncertain", [
    ("86511 2S000", "865112S000", True), ("86511  2S000", "865112S000", True),
    ("58101 2SA70", "581012SA70", True), ("0K08A 19840", "0K08A19840", True),
    ("86511 2s000", "865112S000", True),
    *((wording, "865112S000", False) for wording in (
        "#86511-2S000", "#86511 2S000", "# 86511 2S000", "№86511-2S000",
        "No. 86511-2S000", "P/N 86511 2S000", "PN: 865112S000",
        "part number 86511 2S000", "номер детали 86511 2S000")),
])
def test_part_forms(wording, part, uncertain):
    f = features([{"text": wording, "kind": "text"}])
    assert f["parts"] == [part] and not f["orders"]
    assert f["unconfirmed_parts"] == ([part] if uncertain else [])


@pytest.mark.parametrize("wording", ["#12345", "order 12345", "заказ №12345", "+82 10 1234 5678",
    "010 1234 5678", "KMHD351BMDU030721", "12345 USD", "20000 won", "12345 10pcs",
    "12345 hello", "2015 model"])
def test_other_identifiers(wording):
    f = features([{"text": wording, "kind": "text"}])
    assert not f["parts"]
    if "12345" in wording and wording.startswith(("#", "order", "заказ")):
        assert f["orders"] == ["12345"]
    if len(wording) == 17:
        assert f["vins"] == [wording]


@pytest.mark.parametrize("separator", [", ", " and ", "\n"])
def test_order_of_parts(separator):
    f = features([{"text": "86511 2S000" + separator + "#92101-D3000", "kind": "text"}])
    assert f["parts"] == ["865112S000", "92101D3000"]


@pytest.mark.parametrize("prefix,visible", [("", False), ("# ", True)])
def test_unknown_spaced_part(prefix, visible):
    cfg, ctx, lookup, queried = fixture({**CASES[38], "message": prefix + "86511 2S000"})
    model = AsyncMock()
    model.response.return_value = output(decision(facts=["price"]))
    draft = asyncio.run(assemble(model, cfg, ctx, lookup=lookup))
    assert queried == ["865112S000"]
    assert draft.get("supplier_numbers", []) == (queried if visible else [])
    assert draft.get("not_found_numbers", []) == (queried if visible else [])
    assert ("865112S000" in draft["text"]) == visible
    if not visible:
        assert not draft["basis"]["facts"]


@pytest.mark.parametrize("case_id", [83, 84, 85, 86])
def test_separate_price_question_survives_shipping_only_classification(case_id):
    cfg, ctx, lookup, queried = fixture(CASES[case_id - 1])
    model = AsyncMock()
    model.response.return_value = output(decision(templates=["T54"], facts=["shipping_cost"]))
    draft = asyncio.run(assemble(model, cfg, ctx, lookup=lookup))
    assert queried == ["97133L1100"] and "T33" in draft["basis"]["templates"]


@pytest.mark.parametrize("wording", [
    "Можете отправить 97133-L1100? Сколько стоит доставка?",
    "Can you ship 97133-L1100? How much does shipping cost?",
])
def test_explicit_freight_only_does_not_query_catalog(wording):
    cfg, ctx, lookup, queried = fixture({**CASES[83], "message":wording})
    model = AsyncMock()
    model.response.return_value = output(decision(templates=["T54"], facts=["shipping_cost"]))
    asyncio.run(assemble(model, cfg, ctx, lookup=lookup))
    assert not queried
