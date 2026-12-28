"""Section 7, cases 251–270. Synthetic 1C snapshots, orders, catalog and classifier."""

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from app.api.onec_orders import Detail
from app.services import order_status
from app.services.ai_config import AIConfig
from app.services.sales_drafts import assemble
from app.template_data.editions_0039 import ORDER_STATUS
from tests.sales_acceptance import fixture
from tests.test_onec_orders import detail
from tests.test_sales_script_v32 import decision, output

QUESTION = "Did you ship my order?"
TRACK = "TESTTRACK12345"
SEOUL = ZoneInfo("Asia/Seoul")
WORK = ["Заказ принят", "Ждем товары", "Частично получен"]
CARDS = {
    key: {**card, "version": 1, "code": f"T{index}"}
    for index, (key, card) in enumerate(ORDER_STATUS.items(), start=901)
}
PRIVATE = (
    "98971.38", "71932.45", "Hidden Recipient", "Invisible Street", "Private City",
    "Private Region", "000-TEST", "buyer@example.invalid", "+00000000001",
)


def record(days=5, number="7001", **changes):
    stamp = datetime.now(SEOUL) - timedelta(days=days)
    return {
        "number": number, "order_id": str(uuid4()), "project": "fuelparts",
        "date": stamp.date().isoformat(), "shipping_number": "",
        "cancelled": False, "fully_returned": False, **changes,
    }


def snapshot(*orders, stale=False, error=None):
    timestamp = datetime.now(SEOUL) - timedelta(hours=1 if stale else 0)
    return {
        "status": "unavailable" if error else "matched", "stale": stale, "error": error,
        "checked_at": timestamp.isoformat(), "clients": [{"orders": list(orders)}],
    }


def invoice(order, *, status="Заказ принят", received=(0,), qty=None, **changes):
    data = detail()
    quantities = qty or [1] * len(received)
    items = [
        {
            **data["items"][0], "part": f"TEST{i:06d}", "kind": "MOBS",
            "description": f"Invoice item {i}", "qty": quantities[i], "received_qty": count,
            "price": PRIVATE[1], "amount": PRIVATE[1],
        }
        for i, count in enumerate(received)
    ]
    recipient = dict(zip(("name", "street", "city", "region", "postal", "email", "phone"), PRIVATE[2:]))
    data.update(
        id=order["order_id"], number=order["number"], channel=order.get("sales_channel_number", ""),
        date=order["date"] + "T10:11:12",
        amount=PRIVATE[0], client=PRIVATE[2], recipient=recipient, items=items,
        closed=False, posted=True, returns=False, refunded=0, payment="", status=status,
        tracking="", receipt_status="ok",
    )
    return Detail.model_validate({**data, **changes})


@pytest.fixture
def api(monkeypatch):
    # No test, including an unexpected branch, may call a real 1C endpoint or catalog.
    refresh = AsyncMock(return_value=None)
    fetch = AsyncMock(return_value=None)
    names = Mock(side_effect=lambda items: [item.description for item in items])
    monkeypatch.setattr(order_status, "refresh_customer", refresh)
    monkeypatch.setattr(order_status, "fetch_detail", fetch)
    monkeypatch.setattr(order_status, "item_names", names)
    return SimpleNamespace(refresh=refresh, fetch=fetch, names=names)


def draft(api, *orders, text=QUESTION, card=None, labels=None, manual=(), cache=None, **settings):
    _, ctx, lookup, _ = fixture({"id": 251, "message": text})
    cfg = AIConfig(**{
        "order_lookup_days": 90, "order_delay_days": 14, "order_status_enabled": True,
        "order_work_statuses": WORK, **settings,
    })
    ctx.update(
        conversation_id="synthetic", orders=cache if cache is not None else snapshot(*orders),
        market_cards=CARDS, cards={**ctx["cards"], **{c["code"]: c for c in CARDS.values()}},
        manual=list(manual),
    )
    api.fetch.return_value = card
    model = AsyncMock()
    model.response.side_effect = [
        output(decision(**({"facts": ["order_status"]} if labels is None else labels))),
        output({"paragraphs": ["Please send more details."]}),
    ]
    result = asyncio.run(assemble(model, cfg, ctx, lookup=lookup))
    public = result["text"] + repr(result.get("options", []))
    for value in PRIVATE:
        assert value not in public and value not in repr(model.response.await_args_list)
    return result


def human(reply, *reasons):
    assert reply["kind"] == "human" and not reply["text"]
    if reasons:
        assert reply["reason"] in reasons


def tracked(reply, number="7001"):
    assert reply["kind"] == "template" and list(reply["basis"]["templates"]) == ["T19"]
    assert f"#{number}" in reply["text"] and TRACK in reply["text"]


def template(reply, key, card, received=None):
    assert reply["kind"] == "template"
    assert list(reply["basis"]["templates"]) == [CARDS[key]["code"]]
    if key != "order_partial":
        expected = CARDS[key]["body"].replace("[ORDER NUMBER]", card.number)
        assert reply["text"].strip() == expected.strip()
    facts = reply["basis"]["order_status"]
    assert facts["number"] == card.number and facts["status"] == card.status
    assert facts["checked_at"] and facts["total"] == len(card.items)
    if received is not None:
        assert facts["received"] == received


@pytest.mark.parametrize("stale,error", [(True, None), (False, "timeout")])
def test_251_refresh_for_this_chat_before_using_any_cached_order(api, stale, error):
    old = record(shipping_number="OUTDATED-TRACK")
    fresh = {**old, "shipping_number": TRACK}
    api.refresh.return_value = snapshot(fresh)
    reply = draft(api, cache=snapshot(old, stale=stale, error=error))
    api.refresh.assert_awaited_once_with("synthetic", force=True)
    api.fetch.assert_not_awaited()
    tracked(reply)
    assert "OUTDATED-TRACK" not in reply["text"]


def test_252_timeout_never_uses_stale_tracking(api, monkeypatch):
    async def stalled(*args, **kwargs):
        await asyncio.sleep(0.5)
        return snapshot(record(shipping_number=TRACK))

    monkeypatch.setattr(order_status, "TIMEOUT", 0.01)
    api.refresh.side_effect = stalled
    reply = draft(api, cache=snapshot(record(shipping_number=TRACK), stale=True))
    human(reply, "onec_stale", "onec_unavailable")
    api.refresh.assert_awaited_once()
    api.fetch.assert_not_awaited()


def test_253_thanks_need_no_1c_requests(api):
    draft(api, text="Thanks!", labels={"courtesy_only": True, "no_reply": True},
          cache=snapshot(record(), stale=True))
    api.refresh.assert_not_awaited()
    api.fetch.assert_not_awaited()


def test_254_single_recent_order_with_tracking(api):
    tracked(draft(api, record(shipping_number=TRACK), labels={"templates": ["T19"]}))
    api.refresh.assert_not_awaited()
    api.fetch.assert_not_awaited()


def test_255_two_candidates_are_listed_for_the_manager(api):
    orders = [record(2), record(10, "7002", shipping_number=TRACK)]
    reply = draft(api, *orders)
    human(reply, "ambiguous_order")
    for item in orders:
        assert item["number"] in reply["manager_note"]
        date = datetime.fromisoformat(item["date"])
        assert any(date.strftime(fmt) in reply["manager_note"] for fmt in ("%Y-%m-%d", "%d.%m.%Y"))
    api.fetch.assert_not_awaited()


@pytest.mark.parametrize("ignore", [{"cancelled": True}, {"fully_returned": True}, {"date": ""}])
def test_256_ignore_cancelled_returned_and_undated_candidates(api, ignore):
    wrong = record(3, "7002", shipping_number="WRONG", **ignore)
    tracked(draft(api, wrong, record(shipping_number=TRACK)))
    api.fetch.assert_not_awaited()


@pytest.mark.parametrize("days,window", [(91, 90), (10, 7)])
def test_257_old_order_not_selected_implicitly(api, days, window):
    human(draft(api, record(days, shipping_number=TRACK), order_lookup_days=window), "missing_order")
    api.fetch.assert_not_awaited()


def test_258_processing_after_five_days(api):
    order = record(5)
    card = invoice(order, status="Ждем товары", received=(0, 0))
    reply = draft(api, order, card=card)
    template(reply, "order_processing", card, 0)
    api.fetch.assert_awaited_once_with(order["order_id"])
    api.refresh.assert_not_awaited()


def test_259_partial_receipts_group_lines_and_keep_catalog_names(api):
    order = record(8)
    card = invoice(order, status="Частично получен", received=(1, 0, 1, 0, 0))
    names = [item.description for item in card.items]
    names[0] = "Catalog filter"
    api.names.side_effect = None
    api.names.return_value = names
    reply = draft(api, order, card=card)
    template(reply, "order_partial", card, 2)
    assert "#7001" in reply["text"] and "Invoice item 0" not in reply["text"]
    arrived, waiting = reply["text"].split("Still on the way from our suppliers:")
    for i, item in enumerate(card.items):
        entry = f"• {item.part} — {names[i]}"
        assert entry in (arrived if i in (0, 2) else waiting)
        assert reply["text"].count(item.part) == 1


def test_260_one_of_two_units_is_still_on_the_way(api):
    order = record()
    card = invoice(order, received=(1, 1), qty=(1, 2))
    reply = draft(api, order, card=card)
    template(reply, "order_partial", card, 1)
    arrived, waiting = reply["text"].split("Still on the way from our suppliers:")
    assert card.items[0].part in arrived and card.items[1].part not in arrived
    assert card.items[1].part in waiting


def test_261_complete_receipt_precedes_delay_check(api):
    order = record(20)
    card = invoice(order, received=(1, 2), qty=(1, 2))
    template(draft(api, order, card=card), "order_ready", card, 2)


@pytest.mark.parametrize("status", ["Упакован", "Готов к отправке"])
def test_262_ready_status_precedes_receipt_check(api, status):
    order = record()
    card = invoice(order, status=status, receipt_status="unavailable", received=(None,))
    template(draft(api, order, card=card), "order_ready", card)


@pytest.mark.parametrize("status", ["Ожидаем доплату", "На удержании", "Отменён", "Отмена", "Отменить"])
def test_263_manager_decision_even_if_all_items_received(api, status):
    order = record()
    reply = draft(api, order, card=invoice(order, status=status, received=(1,)))
    human(reply, "order_needs_manager")
    assert status in reply["manager_note"]


def test_263_return_overrides_ready_status(api):
    order = record()
    card = invoice(order, status="Упакован", returns=True)
    human(draft(api, order, card=card), "order_needs_manager")


@pytest.mark.parametrize("days,limit", [(20, 14), (8, 7)])
def test_264_delayed_with_receipt_counts(api, days, limit):
    order = record(days)
    card = invoice(order, received=(1, 1, 1, 0, 0))
    reply = draft(api, order, card=card, order_delay_days=limit)
    human(reply, "order_delayed")
    assert "3 из 5" in reply["manager_note"]


@pytest.mark.parametrize("status,received", [("legacy", (0,)), ("unavailable", (None,)),
                                            ("ok", (None,)), ("ok", (-1,))])
def test_265_missing_or_inconsistent_receipts(api, status, received):
    order = record()
    card = invoice(order, receipt_status=status, received=received)
    human(draft(api, order, card=card), "order_status_unknown")


def test_266_delay_complaint_is_not_a_status_request(api):
    reply = draft(api, record(shipping_number=TRACK), text="I paid a week ago and still nothing!",
                  labels={"facts": ["order_status"], "delay_complaint": True})
    human(reply, "delay_complaint")
    assert any(f["kind"] == "tracking" and f["value"] == TRACK for f in reply["basis"]["facts"])
    api.fetch.assert_not_awaited()


def test_267_unknown_number_never_falls_back_to_the_only_order(api):
    reply = draft(api, record(shipping_number=TRACK), text="Did you ship order #7999?")
    human(reply, "missing_order")
    api.fetch.assert_not_awaited()


def test_267_manual_number_precedes_implicit_selection(api):
    older = record(120, "7002", shipping_number=TRACK)
    tracked(draft(api, record(), older, manual=["7002"]), number="7002")


@pytest.mark.parametrize("received", [(0, 0), (1, 0), (1, 1)])
def test_268_private_order_fields_never_enter_a_reply_or_the_model(api, received):
    order = record()
    card = invoice(order, received=received)
    reply = draft(api, order, card=card)
    assert reply["kind"] == "template"
    assert not any(token in reply["text"] for token in PRIVATE)


@pytest.mark.parametrize("status", ["Статус неизвестен", "Не оплачен"])
def test_269_classifier_cannot_override_unknown_or_unpaid_status(api, status):
    order = record()
    labels = {"templates": [CARDS["order_processing"]["code"]], "facts": ["order_status"]}
    reply = draft(api, order, card=invoice(order, status=status), labels=labels)
    human(reply, "order_needs_manager")
    assert status in reply["manager_note"]


@pytest.mark.parametrize("status", ["Отправлен", "Доставлен"])
def test_269_shipped_without_tracking_needs_manager(api, status):
    order = record()
    human(draft(api, order, card=invoice(order, status=status)), "missing_tracking")


def test_270_status_switch_off_keeps_independent_tracking(api):
    assert not AIConfig().order_status_enabled
    order = record()
    human(draft(api, order, card=invoice(order), order_status_enabled=False))
    tracked(draft(api, {**order, "shipping_number": TRACK}, order_status_enabled=False))
    api.fetch.assert_not_awaited()


def test_legacy_number_date_project_and_channel_must_all_match(api, monkeypatch):
    order = record(number_1c="INV-1", sales_channel_number="123")
    card = invoice(order, number="INV-1", project="fuelparts")
    full = card.model_dump(mode="json")
    del order["order_id"]
    calls = []

    def search(params):
        assert params == {"q": "INV-1", "page": 1, "page_size": 100}
        calls.append(params)
        wrong = [{**full, "id": str(uuid4()), **diff} for diff in [
            {"date": "2021-01-02T03:04:05"}, {"channel": "other"}, {"project": "test"},
        ]]
        return dict(total=4, page=1, page_size=100, orders=[*wrong, full])

    monkeypatch.setattr(order_status, "_get", search)
    reply = draft(api, order, card=card)
    assert len(calls) == 1
    assert reply["kind"] == "template" and f"#{card.channel}" in reply["text"]
    assert reply["basis"]["order_status"]["number"] == card.channel
    api.fetch.assert_awaited_once_with(str(card.id))
    api.fetch.reset_mock()
    human(draft(api, order, card=card.model_copy(update={"id": uuid4()})), "order_status_unknown")
    monkeypatch.setattr(order_status, "_get", lambda p: dict(
        total=2, page=1, page_size=100, orders=[full, {**full, "id": str(uuid4())}],
    ))
    api.fetch.reset_mock()
    human(draft(api, order, card=card), "order_status_unknown")
    api.fetch.assert_not_awaited()


def test_single_partially_received_line_does_not_claim_nothing_arrived(api):
    order = record()
    card = invoice(order, received=(1,), qty=(2,))
    reply = draft(api, order, card=card, tracking_enabled=False)
    template(reply, "order_partial", card, 0)
    first, second = reply["text"].split("Still on the way from our suppliers:")
    assert card.items[0].part not in first and card.items[0].part in second


def test_status_allowlist_and_tracking_switch_are_independent(api):
    order = record()
    card = invoice(order)
    human(draft(api, order, card=card, order_work_statuses=["Ждем товары"]), "order_needs_manager")
    human(draft(api, order, card=invoice(order, payment="Unpaid")), "order_needs_manager")
    human(draft(api, order, card=invoice(order, refunded=1)), "order_needs_manager")
    human(draft(api, order, card=invoice(order, status="Отправлен", tracking=TRACK),
                tracking_enabled=False), "tracking_disabled")
    template(draft(api, order, card=card, tracking_enabled=False), "order_processing", card, 0)


def test_customer_ambiguous_never_reads_an_invoice(api):
    cache = {**snapshot(record()), "status": "multiple"}
    human(draft(api, cache=cache), "ambiguous_order")
    api.fetch.assert_not_awaited()


@pytest.mark.parametrize("reference", ["order #1234567", "order #ABC-789", "Order no. 111", "заказ №123-45"])
def test_explicit_nonstandard_reference_blocks_implicit_fallback(api, reference):
    reply = draft(api, record(shipping_number=TRACK), text=f"Did you ship {reference}?", manual=["7001"])
    human(reply, "missing_order")
    api.fetch.assert_not_awaited()


def test_no_legacy_lookup_using_only_a_website_number(api, monkeypatch):
    legacy = record()
    legacy.pop("order_id")
    monkeypatch.setattr(order_status, "_get", lambda _: pytest.fail("unsafe lookup"))
    human(draft(api, legacy), "order_status_unknown")
    api.fetch.assert_not_awaited()


@pytest.mark.parametrize("received,qty", [(0.5, 1), (0, 1.5)])
def test_fractional_line_quantities_are_inconsistent(api, received, qty):
    order = record()
    human(draft(api, order, card=invoice(order, received=(received,), qty=(qty,))), "order_status_unknown")


@pytest.mark.parametrize("changes", [{"status": "Отмена"}, {"returns": True, "refunded": PRIVATE[0]}])
def test_legacy_contacts_without_cancellation_and_return_flags_are_verified(api, changes):
    active = record(shipping_number=TRACK)
    obsolete = record(number="7777", shipping_number="OTHER")
    for item in (active, obsolete):
        item.pop("cancelled")
        item.pop("fully_returned")
    api.fetch.side_effect = [invoice(obsolete, **changes), invoice(active, status="Отправлен", tracking=TRACK)]
    tracked(draft(api, obsolete, active))
    assert api.fetch.await_count == 2


def test_unverified_legacy_order_is_never_used_for_implicit_tracking(api):
    order = record(shipping_number=TRACK)
    order.pop("cancelled")
    human(draft(api, order, card=None), "order_status_unknown")


def test_legacy_61_delay_complaint_retains_verified_tracking_in_private_basis(api):
    from tests.sales_acceptance import CASES
    case = next(c for c in CASES if c["id"] == 61)
    order = {"number": "7004", "shipping_number": TRACK, "project": "fuelparts"}
    reply = draft(api, order, text=case["message"], order_status_enabled=False,
                  labels={"templates": ["T19"], "facts": ["tracking"], "delay_complaint": True})
    human(reply, "delay_complaint")
    assert any(f["kind"] == "tracking" and f["value"] == TRACK for f in reply["basis"]["facts"])
    api.fetch.assert_not_awaited()
