"""Synthetic web references, separate 1C identifiers and offline reply rendering."""

from unittest.mock import Mock

import pytest

from app.models import Notification, now, uid
from app.services import order_warnings
from app.services.ai_config import AIConfig
from app.services.draft_assembly import verified_order
from app.services.reply_templates import REPEATS, render
from app.template_data.editions_0039 import ORDER_STATUS, approved_cards
from app.template_data.order_warnings import ORDER_WARNINGS
from tests import test_order_status as status
from tests.test_order_references import choose

SITE = "".join(map(str, range(1, 5)))
CHANNEL = "#" + SITE
INTERNAL = "00ТЕ-" + "0" * 5 + "1"
api = status.api


def web_order(**changes):
    return status.record(3, CHANNEL, number_1c=INTERNAL, sales_channel_number=CHANNEL, **changes)


@pytest.mark.parametrize("prefix", ["order ", "Order #", "order number ", "заказ №", "order # "])
def test_explicit_website_number(prefix):
    order = web_order()
    assert choose(prefix + SITE, status.record(), order) == (order, SITE, "", "")


@pytest.mark.parametrize("manual", [SITE, CHANNEL, " № " + SITE])
def test_attached_website_number(manual):
    order = web_order()
    assert choose("order?", status.record(), order, manual=[manual]) == (order, SITE, "", "")


def test_implicit_and_unknown_references():
    order = web_order()
    assert choose("order?", order) == (order, SITE, "", "")
    assert choose("order " + SITE[::-1], order, manual=[CHANNEL])[2] == "missing_order"
    assert choose("order " + SITE, order, web_order())[2] == "ambiguous_order"
    assert choose(CHANNEL + " #" + SITE[::-1], order)[2] == "missing_order"
    assert choose("1С заказ №" + INTERNAL.lower(), order)[1] == SITE
    assert choose("order " + "0" + SITE, order)[2] == "missing_order"


def test_website_aliases_are_normalized_without_matching_an_unlabelled_invoice():
    order = web_order(shipping_number=status.TRACK)
    order["number"] = ""
    order["sales_channel_number"] = " № Ab " + SITE
    assert choose("order #aB" + SITE, order)[0] == order
    order.update(number_1c=SITE, sales_channel_number=SITE[::-1])
    cache = status.snapshot(order)
    assert verified_order(cache, [SITE])[1] == "missing_order"
    facts, reason = verified_order(cache, [SITE], wording="1C order #" + SITE)
    assert not reason and facts["order_no"] == order["sales_channel_number"]


@pytest.mark.parametrize("prefix", ["tracking order ", ""])
def test_tracking_with_or_without_a_reference(api, prefix):
    order = web_order(shipping_number=status.TRACK)
    reply = status.draft(api, order, text=prefix + SITE if prefix else "order?")
    status.tracked(reply, SITE)
    assert "##" not in reply["text"] and INTERNAL not in reply["text"]
    api.fetch.assert_not_awaited()


@pytest.mark.parametrize("received,key", [
    ((0,), "order_processing"), ((1, 0), "order_partial"), ((1,), "order_ready"),
])
def test_unshipped_templates_use_the_web_number(api, received, key):
    order = web_order()
    card = status.invoice(
        order, number=INTERNAL, project=order["project"], channel=CHANNEL, received=received,
    )
    reply = status.draft(api, order, text="order?", card=card)
    assert list(reply["basis"]["templates"]) == [status.CARDS[key]["code"]]
    assert CHANNEL in reply["text"] and INTERNAL not in reply["text"] and "##" not in reply["text"]


@pytest.mark.parametrize("prefix", ["#", " № ", " # № "])
def test_every_approved_order_slot_has_one_prefix(prefix):
    fields = dict(order_no=prefix + SITE, amount="1", invoice_id="TEST", tracking=status.TRACK,
                  date="today", ship_day="today", part_no="PART", description="test")
    for code, card in {**approved_cards(), **ORDER_WARNINGS, **ORDER_STATUS}.items():
        if "[ORDER NUMBER]" not in card["body"]:
            continue
        groups = [[fields] for _ in range(REPEATS.get(code, 0))]
        body = render(code, card["body"], fields, groups)
        assert body.count(CHANNEL) == 1 and "##" not in body and "#№" not in body, code


@pytest.mark.parametrize("chat", [None, "linked"])
@pytest.mark.parametrize("channel", [CHANNEL, "№ " + SITE, ""])
def test_warning_draft_copy_and_staff_notice(monkeypatch, chat, channel):
    db = Mock()
    db.get.return_value = None
    db.scalars.return_value = [uid()]
    order = status.invoice(web_order(), number=INTERNAL, channel=channel)
    cards = {key: dict(card, code=key, version=1) for key, card in ORDER_WARNINGS.items()}
    lines = [dict(kind=kind, part="PART", description="test") for kind in ("market", "rhd")]
    monkeypatch.setattr(order_warnings, "warning_lines", lambda *args: lines)
    monkeypatch.setattr(order_warnings, "register_dialogs", lambda *args: {})
    monkeypatch.setattr(order_warnings, "newest_whatsapp", lambda *args: chat)
    monkeypatch.setattr(order_warnings, "recent_sent", lambda *args: {})
    monkeypatch.setattr(order_warnings, "market_cards", lambda db: cards)
    event = order_warnings.process_order(db, AIConfig(), order, None, now())
    added = [call.args[0] for call in db.add.call_args_list]
    notice, = [row.payload for row in added if isinstance(row, Notification)]
    visible = notice["title"] + " " + notice["text"]
    assert INTERNAL in visible and (not channel or SITE in visible)
    body = event.body if chat else notice["copy_body"]
    assert body.count(CHANNEL if channel else "#" + INTERNAL) == 1 and "##" not in body
    if channel:
        assert INTERNAL not in body


@pytest.mark.parametrize("value", ["№ #", "#\n" + SITE, SITE + "##X"])
def test_invalid_order_slot(value):
    with pytest.raises(ValueError):
        render("T19", "#[ORDER NUMBER]", {"order_no": value}, [])
