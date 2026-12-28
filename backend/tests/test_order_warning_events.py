"""Section 6 event cases. Disposable PostgreSQL, in-memory catalog, no transports."""

import os
import sqlite3
from contextlib import closing
from datetime import timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.api.onec_orders import Detail
from app.core.db import SessionLocal
from app.models import (
    AIDraft,
    Conversation,
    Customer,
    CustomerIdentity,
    Message,
    Notification,
    OrderWarning,
    User,
    now,
    uid,
)
from app.services import order_warnings
from app.services.ai_config import AIConfig
from app.services.procurement_progress import availability, invoice_lines
from app.template_data.order_warnings import ORDER_WARNINGS
from tests.isolated_database import isolated_database
from tests.test_onec_orders import detail

pytestmark = pytest.mark.skipif(
    os.getenv("CRM_INTEGRATION_TEST") != "1", reason="requires isolated PostgreSQL"
)

RACK = "XR00500005"
DASH = "XD00400004"
LAMP = "XL00300003"
GEARBOX = "XT00100001"
NAMES = {
    RACK: "GEAR ASSY-STEERING",
    DASH: "CRASH PAD ASSY-MAIN",
    LAMP: "LAMP ASSY-HEAD",
    GEARBOX: "ATA & TQ/CONV ASSY",
}
EMAIL = "orders@example.invalid"


@pytest.fixture(scope="module", autouse=True)
def database():
    with isolated_database():
        yield


@pytest.fixture
def case(monkeypatch):
    with SessionLocal() as db, closing(sqlite3.connect(":memory:")) as catalog:
        catalog.row_factory = sqlite3.Row
        catalog.execute(
            "CREATE TABLE articles(part_number TEXT, nomenclature_type TEXT, english_name TEXT)"
        )
        # Different suppliers can use the same number for entirely different parts.
        catalog.executemany("INSERT INTO articles VALUES (?, ?, ?)", [
            (RACK, "RNKR", "FILTER ASSY-ENGINE OIL"),
            (LAMP, "RNKR", NAMES[DASH]),
            *((number, "MOBS", name) for number, name in NAMES.items()),
        ])
        users = [
            User(email=uid() + "@example.invalid", password_hash=uid(), role=role, active=active)
            for role, active in [("admin", True), ("manager", True), ("manager", False)]
        ]
        buyer = Customer(country="DE", language="en")
        db.add_all([buyer, *users])
        db.flush()
        db.add(CustomerIdentity(customer_id=buyer.id, type="email", value=EMAIL, verified=True))
        chat = Conversation(channel_id=uid(), chat_id=uid(), customer_id=buyer.id)
        db.add(chat)
        db.flush()
        at = now()
        inbound = Message(
            conversation_id=chat.id, channel_id=chat.channel_id, external_id=uid(),
            direction="in", author_type="customer", created_at=at, body="Test inquiry",
        )
        db.add(inbound)
        db.flush()
        links = [dict(id=chat.id, channel="whatsapp", label="Test chat")]
        monkeypatch.setattr(
            order_warnings, "register_dialogs", lambda db, orders: {o.id: links for o in orders}
        )
        monkeypatch.setattr(order_warnings, "contacts", lambda order: ({EMAIL}, set()))
        yield SimpleNamespace(
            db=db, cfg=AIConfig(), catalog=catalog, at=at, chat=chat, inbound=inbound,
            buyer=buyer, links=links, recipients={u.id for u in users if u.active},
        )


def invoice(country, *numbers):
    raw = detail()
    line = raw["items"][0]
    raw.update(
        country=country, country_name="", client_emails=[EMAIL], status="Заказ принят",
        closed=False, receipt_status="ok",
        items=[
            dict(line, part=n, kind="001", kind_name="MOBS", description="", qty=1, received_qty=0)
            for n in numbers
        ],
    )
    return Detail.model_validate(raw)


def process(case, order):
    case.db.flush()
    order_warnings.process_order(case.db, case.cfg, order, case.catalog, case.at)
    case.db.flush()
    event = case.db.scalars(select(OrderWarning)).one()
    assert event.id == str(order.id)
    return event


def notices(case):
    return case.db.scalars(select(Notification).where(Notification.kind == "order.market")).all()


def notice(case, order):
    rows = notices(case)
    assert sorted(n.user_id for n in rows) == sorted(case.recipients)
    for n in rows:
        assert n.payload["order_id"] == str(order.id)
        assert n.payload["order_number"] == order.number
        assert order.channel in n.payload["title"]
        assert order.number in n.payload["title"] and order.country in n.payload["title"]
    return rows[0].payload


def rendered(kind, order, part):
    template = ORDER_WARNINGS["order_warning_" + kind]["body"]
    return (
        template.replace("[ORDER NUMBER]", order.channel)
        .replace("[PART NUMBER]", part)
        .replace("[DESCRIPTION]", NAMES[part]).strip()
    )


@pytest.mark.parametrize("country, part, kind", [
    pytest.param("SC", RACK, "rhd", id="231-steering"),
    pytest.param("US", DASH, "market", id="232-dashboard"),
])
def test_order_draft_and_one_notification_per_active_recipient(case, country, part, kind):
    order = invoice(country, part)
    event = process(case, order)
    payload = notice(case, order)
    assert event.decision == "pending" and event.message_id is None
    assert event.conversation_id == payload["conversation_id"] == case.chat.id
    assert event.number == order.number and event.basis["market_added"] == [kind]
    assert event.body.strip() == rendered(kind, order, part)
    assert event.expires_at == case.at + timedelta(days=14)
    assert event.basis["country"] == country and event.basis["order_number"] == order.number
    assert event.basis["checked_at"] == case.at.isoformat()
    assert event.basis["lines"] == [
        dict(line=1, part=part, kind=kind, description=NAMES[part])
    ]
    assert part in payload["text"] and NAMES[part] in payload["text"]
    assert case.db.scalar(select(Message.id).where(Message.direction == "out")) is None
    assert case.db.scalar(select(AIDraft.id)) is None


@pytest.mark.parametrize("country, part, customer_type", [
    pytest.param("KR", DASH, "retail", id="233-korean-dashboard"),
    pytest.param("DE", LAMP, "retail", id="234-german-light"),
    pytest.param("DE", GEARBOX, "partner", id="236-partner-gearbox"),
])
def test_no_warning(case, country, part, customer_type):
    case.buyer.customer_type = customer_type
    event = process(case, invoice(country, part))
    assert event.decision == "seen" and not event.body
    assert not notices(case)


def test_235_retail_unit_only_notifies_staff(case):
    order = invoice("DE", GEARBOX)
    event = process(case, order)
    payload = notice(case, order)
    assert event.decision == "notice" and not event.body and not payload["copy_body"]
    assert "проверьте, можем ли поставить" in payload["text"].lower()


def test_237_two_lines_one_kind(case):
    order = invoice("SC", RACK, LAMP)
    event = process(case, order)
    assert event.decision == "pending" and event.basis["market_added"] == ["rhd"]
    for part in (RACK, LAMP):
        assert event.body.count(f"• {part} — {NAMES[part]}") == 1
    assert event.body.count("Vehicles in South Korea") == 1
    notice(case, order)


def test_238_two_kinds_combined_in_order(case):
    order = invoice("AU", DASH)
    event = process(case, order)
    assert event.decision == "pending" and event.basis["market_added"] == ["market", "rhd"]
    first = event.body.index("This dashboard")
    second = event.body.index("Vehicles in South Korea")
    assert first < second
    assert DASH in event.body[:first] and DASH in event.body[first:second]
    for phrase in (
        "Hello!", f"#{order.channel}.", "Please note one detail",
        "This dashboard", "Vehicles in South Korea", "Please check with your local dealer by VIN",
    ):
        assert event.body.count(phrase) == 1
    notice(case, order)


def test_239_no_linked_whatsapp_full_text_to_copy(case):
    case.links.clear()
    order = invoice("US", DASH)
    event = process(case, order)
    assert event.decision == "notice" and not event.conversation_id
    payload = notice(case, order)
    assert not payload["conversation_id"]
    assert payload["copy_body"].strip() == rendered("market", order, DASH)


def test_newest_linked_whatsapp_by_message_time(case):
    case.inbound.created_at = case.at - timedelta(hours=1)
    for channel, age in [("whatsapp", 2), ("email", 0)]:
        chat = Conversation(
            channel_id=uid(), chat_id=uid(), chat_type=channel, customer_id=case.buyer.id
        )
        case.db.add(chat)
        case.db.flush()
        case.db.add(Message(
            conversation_id=chat.id, channel_id=chat.channel_id, external_id=uid(),
            direction="in", author_type="customer", created_at=case.at - timedelta(hours=age),
            body="Test inquiry",
        ))
        case.links.insert(0, dict(id=chat.id, channel=channel, label="Additional chat"))
    order = invoice("SC", RACK)
    event = process(case, order)
    assert event.decision == "pending" and event.conversation_id == case.chat.id
    assert notice(case, order)["conversation_id"] == case.chat.id


@pytest.mark.parametrize("rejected", [False, True], ids=["243-edited-order", "245-rejected"])
def test_repeat_does_not_replace_warning_or_duplicate_notifications(case, rejected):
    order = invoice("SC", RACK)
    event = process(case, order)
    assert event.decision == "pending"
    before = event.body
    original = {n.id for n in notices(case)}
    if rejected:
        event.decision = "rejected"
        event.decided_at = now()
    else:
        order.items.extend(invoice("SC", LAMP).items)
    case.db.flush()
    case.db.expire_all()
    again = process(case, order)
    assert again.decision == ("rejected" if rejected else "pending")
    assert again.body == before and not again.message_id
    notice(case, order)
    assert original == {n.id for n in notices(case)}


def test_244_recent_delivered_chat_warning_suppresses_draft(case):
    at = case.at - timedelta(days=10)
    day = at.astimezone(ZoneInfo("Asia/Seoul")).date().isoformat()
    case.inbound.created_at = at - timedelta(minutes=1)
    delivered = Message(
        conversation_id=case.chat.id, channel_id=case.chat.channel_id, external_id=uid(),
        direction="out", author_type="user", status="sent", created_at=at, sent_at=at,
        body="Texte traduit.",
    )
    case.db.add(delivered)
    case.db.flush()
    case.db.add(AIDraft(
        conversation_id=case.chat.id, inbound_id=case.inbound.id, message_id=delivered.id,
        state="ready", decision="sent", created_at=at, decided_at=at,
        policy={"kind": "template", "basis": {"market_added": ["rhd"]}},
    ))
    order = invoice("SC", RACK)
    event = process(case, order)
    payload = notice(case, order)
    assert event.decision == "notice" and not payload["copy_body"]
    assert "клиент уже предупреждён" in payload["text"].lower() and day in payload["text"]


def test_249_missing_catalog_uses_invoice_name_then_configured_prefix(case):
    part = "ZX12399999"
    group = next(group for group in case.cfg.part_groups if group.key == "headlights")
    group.prefixes.append(part[:5])
    order = invoice("SC", part, "ZX45699999")
    order.items[1].description = NAMES[RACK]
    event = process(case, order)
    assert event.decision == "pending" and event.basis["market_added"] == ["rhd"]
    assert part in event.body and f"ZX45699999 — {NAMES[RACK]}" in event.body


def test_250_warning_leaves_procurement_and_order_unchanged(case):
    order = invoice("SC", RACK)
    before = order.model_dump()
    lines = invoice_lines(order)
    assert process(case, order).decision == "pending"
    assert order.model_dump() == before and invoice_lines(order) == lines
    line = invoice_lines(order)[RACK, "MOBS"]
    assert not line["blocked"] and availability(line, [])["free"] == 1
