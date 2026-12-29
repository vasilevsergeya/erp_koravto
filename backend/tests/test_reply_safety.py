"""Cases 351–383. Synthetic fixtures, no customer, carrier or supplier connections."""
import asyncio
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from alembic import command
from alembic.config import Config
from fastapi import HTTPException
from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import AIDraft, Conversation, Message, QuickReply, uid
from app.services.ai import source_hash
from app.services.ai_config import AIConfig
from app.services.dialog_languages import profile_language
from app.services.dialog_summary import message_batches
from app.services.draft_assembly import template_reply
from app.services.message_warnings import warnings
from app.services.reply_templates import has_unfilled, layout
from app.services.sales_drafts import assemble
from app.services.shipment_reply import shipment_evidence, tracking_fields
from app.services.site_prices import notices, search_url
from app.services.supplier_facts import CatalogAnswer, CatalogKind
from app.services.translation_values import EditCheck, changed, confirm_edits
from app.services.translations import translate_wire
from app.services.wazzup_stub import NOTICE, PARTIAL, PREFIX, display
from app.template_data.editions_0040 import ORDER_LINKS, T88
from app.wazzup_stubs import repair
from tests import test_bilingual_dialogs as bilingual
from tests.isolated_database import isolated_database
from tests.sales_acceptance import CARDS, fixture
from tests.test_sales_script_v32 import decision, isolated, output

STUB = PREFIX + "\nCheck this message on your device"
TEST_MESSAGE = "Проверьте расчёт\nHello! Your order is ready."
CFG = AIConfig()


@pytest.mark.parametrize("country,lang,translated,count", [
    ("GB", "en", False, 1), ("KZ", "en", False, 0), ("CY", "ru", False, 0),
    ("", "en", False, 1), ("DE", "en", True, 0), ("UA", "uk", False, 0),
])
def test_351_to_356_cyrillic(country, lang, translated, count):
    result = warnings(TEST_MESSAGE, country, lang, translated, CFG)
    assert len(result) == count
    if count:
        assert ("страна клиента — Великобритания (GB)" if country else "страна клиента неизвестна") in result[0]
        assert "«Проверьте расчёт»" in result[0]


@pytest.mark.parametrize("line", [
    "**Менеджер**", "# Draft", "| Item | Price |", ":-- | --:", "```", " ** оТВет КЛИЕНТУ : **",
])
def test_357_markup_even_when_translated(line):
    for translated in (False, True):
        result = warnings("Hello\n" + line, "KZ", "en", translated, CFG)
        assert len(result) == 1 and "служебная разметка" in result[0]


def test_358_359_both_and_normal_formatting():
    result = warnings("Ответ клиенту:\n| Part | Price |", "SA", "en", False, CFG)
    assert len(result) == 2 and "русские слова" in result[0] and "разметка" in result[1]
    assert not warnings("Order #1234, *important*\n• Part\n- Qty\n1. yes\nда", "SA", "en", False, CFG)


@pytest.fixture
def dialog():
    setup = bilingual.BilingualAcceptance("runTest")
    setup.setUp()
    yield setup
    setup.tearDown()


@isolated
def test_360_unedited_draft_never_asks(dialog):
    with SessionLocal.begin() as db:
        draft = db.get(AIDraft, dialog.did)
        draft.body, draft.language = "**Запрос получен**", "ru"
        draft.manager_versions = {}
    reply = dialog.client.post(f"/api/drafts/{dialog.did}/send",
        json={"source_language": "ru", "target_language": "original"})
    assert reply.status_code == 200, reply.text


@isolated
def test_361_private_notes_never_ask(dialog):
    response = dialog.client.post(f"/api/conversations/{dialog.cid}/messages", json={
        "text": "**Проверьте расчёт**", "client_id": uid(), "is_private_note": True,
    })
    assert response.status_code == 201 and response.json()["is_private_note"]


def test_362_toggle_and_custom_list():
    assert not warnings("**Текст**", "US", "en", False, AIConfig(confirm_service_text=False))
    assert not warnings("Текст", "US", "en", False, AIConfig(cyrillic_countries=["US"]))
    assert all(not warnings("Проверка", "", lang, False, CFG)
               for lang in "ru uk be bg sr mk kk ky tg mn".split())


@isolated
def test_363_warning_is_bound_to_exact_body_and_no_message_is_created(dialog):
    path = f"/api/conversations/{dialog.cid}/messages"
    body = {"text": TEST_MESSAGE, "client_id": uid(), "source_language": "ru", "target_language": "original"}
    first = dialog.client.post(path, json=body)
    assert first.status_code == 409, first.text
    data = first.json()["detail"]
    assert data["warnings"] == [f"В тексте есть русские слова, а страна клиента — Соединенные Штаты (US): «{TEST_MESSAGE.splitlines()[0]}»"]
    body.update(value_confirmation=data["confirmation"], text=TEST_MESSAGE + "!")
    second = dialog.client.post(path, json=body)
    assert second.status_code == 409
    with SessionLocal() as db:
        assert not db.get(Message, body["client_id"])
    body["value_confirmation"] = second.json()["detail"]["confirmation"]
    assert dialog.client.post(path, json=body).status_code == 201


def test_363_both_checks_share_a_confirmation():
    chat = SimpleNamespace(phone="")
    with patch("app.services.ai_config.settings", return_value=CFG):
        def confirm(body, token=""):
            confirm_edits(None, EditCheck(value_confirmation=token), "user", "cid", "draft", body,
                          "USD 12", chat=chat)
        text = "**Ответ клиенту:**\nUSD 15"
        with pytest.raises(HTTPException) as exc:
            confirm(text)
        detail = exc.value.detail
        assert detail["removed"] == ["USD 12"] and len(detail["warnings"]) == 2
        confirm(text, detail["confirmation"])
        with pytest.raises(HTTPException):
            confirm(text + "!", detail["confirmation"])


def incoming(value=STUB, kind="text"):
    return {"role": "in", "text": value, "kind": kind}


@pytest.mark.parametrize("count,manual", [(1, False), (3, False), (1, True)])
def test_364_367_370_only_stubs_never_reach_model(count, manual):
    cfg, ctx, lookup, _ = fixture({"id": 364, "message": STUB})
    ctx.update(block=[incoming()] * count, manual_requested=manual)
    model = AsyncMock()
    result = asyncio.run(assemble(model, cfg, ctx, lookup=lookup))
    assert result["kind"] == "human" and result["reason"] == "wazzup_stub"
    assert result["suggestions"] == ["T88"] and not result["text"]
    assert result["manager_note"] == result["human_reason"] == NOTICE
    assert T88["mode"] == "manual" and "T88" not in ctx["cards"]
    model.response.assert_not_awaited()


@pytest.mark.parametrize("current", [True, False])
def test_365_368_stub_excluded_from_all_classifier_inputs(current):
    cfg, ctx, lookup, _ = fixture({"id": 365, "message": "Is 865112S000 available?"})
    ctx["block" if current else "previous"].insert(0, incoming())
    model = AsyncMock()
    model.response.return_value = output(decision(facts=["price"], price_request="price"))
    result = asyncio.run(assemble(model, cfg, ctx, lookup=lookup))
    assert "T33" in result["basis"]["templates"]
    assert (PARTIAL in result.get("manager_note", "")) == current
    assert PREFIX not in repr(model.response.await_args_list) and "Wazzup" not in result["text"]


def test_366_photos_without_text():
    cfg, ctx, lookup, _ = fixture({"id": 366, "message": STUB})
    ctx["block"] += [incoming("", "image"), incoming("", "image")]
    result = asyncio.run(assemble(AsyncMock(), cfg, ctx, lookup=lookup))
    assert result["reason"] == "photo_only" and PARTIAL in result["manager_note"]


def test_369_exact_service_prefix_only():
    msg = SimpleNamespace(direction="in", text=STUB, body=STUB)
    assert display(msg) == NOTICE and not list(message_batches([msg]))
    assert profile_language(STUB) is None
    msg.body = STUB.splitlines()[1]
    assert display(msg) == msg.body
    msg.body, msg.direction = STUB, "out"
    assert display(msg) == STUB


@isolated
def test_370_repair_is_idempotent_and_does_not_change_messages_or_counters(dialog):
    with SessionLocal.begin() as db:
        chat = db.get(Conversation, dialog.cid)
        chat.inbound_seq, chat.unread_count = 1, 1
        inbound = db.get(Message, dialog.inbound)
        inbound.body = STUB
        draft = db.get(AIDraft, dialog.did)
        draft.source_hash = source_hash(inbound)
        db.flush()
        assert repair(db, dialog.cid, dialog.did, apply=False)
        assert draft.body
        assert repair(db, dialog.cid, dialog.did, apply=True)
        assert not repair(db, dialog.cid, dialog.did, apply=True)
        assert not draft.body and draft.reason == "wazzup_stub" and draft.auto_at is None
        assert chat.human_reason == NOTICE and chat.state == "waiting_us" and chat.unread_count == 1
        assert db.scalars(select(Message).where(Message.conversation_id == chat.id)).all() == [inbound]
        assert inbound.body == STUB


@pytest.mark.parametrize("tracking,carrier,expected", [
    ("111111111111", "Fedex", "FedEx"), ("EG000000000KR", "EMS", "EMS"),
    ("111111111111", "", "FedEx"), ("AB000000000KR", "", "EMS"), ("TEST-TRACK", "", ""),
])
def test_371_to_377_shipped(tracking, carrier, expected):
    for date_known in (True, False):
        shipped = date(2020, 12, 22) if date_known else None
        values = tracking_fields(tracking, CFG, carrier=carrier, shipped=shipped)
        body = template_reply(CARDS["T19"], [], dict(values, order_no="#TEST-9100", tracking=tracking), "")
        verb = "was shipped on December 22, 2020" if shipped else "has been shipped"
        suffix = " by " + expected if expected else ""
        assert f"Good news! Your order #TEST-9100 {verb}{suffix}." in body
        assert f"Tracking number: {tracking}" in body
        if expected:
            url = "https://t.17track.net/en#nums=" if expected == "EMS" else "https://www.fedex.com/fedextrack/?trknbr="
            assert f"Track your parcel: {url}{tracking}" in body
        else:
            assert "Track your parcel" not in body
        assert not has_unfilled(body) and "##" not in body and "\n\n\n" not in body
        spanish = body.replace("was shipped on December", "fue enviado el").replace("Your order", "Tu pedido")
        assert not changed(body, spanish)


def test_374_only_first_reliable_event_never_label_or_poll_time():
    db = Mock()
    db.scalars.return_value.all.return_value = ["doc"]
    scan = SimpleNamespace(status="accepted", event_at=datetime(2020, 12, 21, 17, tzinfo=timezone.utc))
    db.scalar.side_effect = ["doc", scan]
    assert shipment_evidence(db, "111111111111", "invoice") == ("FedEx", date(2020, 12, 22))
    db.scalar.side_effect = ["doc", SimpleNamespace(status="delivered", event_at=scan.event_at)]
    assert shipment_evidence(db, "111111111111", "invoice") == ("FedEx", None)
    db.scalars.return_value.all.return_value = ["first", "second"]
    assert shipment_evidence(db, "111111111111", "invoice") == ("", None)
    from app.services.shipment_reply import KST

    year = datetime.now(KST).year
    assert tracking_fields("111111111111", CFG, shipped=date(year, 1, 1))["ship_date"] == "January 1"


def item(i, kind=CatalogKind.AVAILABLE, missing=False):
    number = "TEST" + str(100000 + i)
    url = search_url(number) if missing else "https://crdi.online/products/part-" + number
    return CatalogAnswer(number, kind, "25.40", "FILTER", site_url=url)


@pytest.mark.parametrize("count", [3, 10, 11, 12])
def test_378_381_list_links_are_adjacent_and_bounded(count):
    answers = [item(i) for i in range(count)]
    body = template_reply(CARDS["T61"], answers, {}, "")
    assert (ORDER_LINKS in body) == (count <= 10)
    assert body.count("/products/") == (count if count <= 10 else 0)
    assert body.count("\n•") == count
    if count <= 10:
        rows = body.split("\n\n")[2].splitlines()
        for i, answer in enumerate(answers):
            assert answer.number in rows[i * 2] and rows[i * 2 + 1] == answer.site_url


def test_379_mixed_list():
    answers = [item(0), item(1, CatalogKind.UNAVAILABLE), item(2, CatalogKind.NOT_FOUND)]
    body = template_reply(CARDS["T61"], answers, {}, "")
    assert ORDER_LINKS in body and body.count("/products/") == 1
    assert answers[0].site_url + "\n• " + answers[1].number in body


def test_380_missing_product_has_no_search_link():
    answers = [item(0), item(1, missing=True)]
    body = template_reply(CARDS["T61"], answers, {}, "")
    assert ORDER_LINKS not in body and body.count("/products/") == 1
    assert "search?q" not in body and "enter the part number in the search box" in body
    assert list(notices([{"number": "TEST100001", "site_status": "not_found"}])) == [
        "Товара нет на сайте: TEST100001"
    ]


def test_382_removed_url_is_one_value_not_a_set_of_numbers():
    first = item(0)
    body = template_reply(CARDS["T61"], [first, item(1)], {}, "")
    edited = body.replace(first.site_url + "\n", "")
    with patch("app.services.ai_config.settings", return_value=CFG), pytest.raises(HTTPException) as exc:
        confirm_edits(None, EditCheck(), "u", "c", [], edited, body)
    assert exc.value.detail["removed"] == [first.site_url]


def test_383_preserve_urls_in_arabic():
    body = template_reply(CARDS["T61"], [item(0), item(1)], {}, "")
    async def translation(_, payload, purpose):
        masked = payload["input"][0]["content"]
        assert "/products/" not in masked
        return dict(status="completed", output=output({"text": masked.replace("Hello", "مرحبا")}))
    adapter = AsyncMock()
    adapter.request.side_effect = translation
    result = asyncio.run(translate_wire(adapter, "test", body, "en", "ar"))
    assert not changed(body, result)
    assert item(0).site_url + "\n• " + item(1).number in result


@isolated
def test_0040_rollback_and_reapply():
    with isolated_database(), SessionLocal() as db:
        cfg = Config("alembic.ini")
        cfg.attributes["connection"] = db.connection()
        query = select(QuickReply.template_code, QuickReply.version, QuickReply.body).where(
            QuickReply.template_code.in_(("T19", "T61", "T88"))
        )
        expected = set(db.execute(query))
        command.downgrade(cfg, "0039_preparation_days")
        prior = {code: (v, text) for code, v, text in db.execute(query)}
        assert "T88" not in prior and prior["T61"][0] == 4 and "[PRODUCT LINK]" not in prior["T61"][1]
        command.upgrade(cfg, "0040_reply_safety")
        assert set(db.execute(query)) == expected
        for code, version, body in expected:
            layout(code, body)
            assert body == (T88 if code == "T88" else CARDS[code])["body"]
