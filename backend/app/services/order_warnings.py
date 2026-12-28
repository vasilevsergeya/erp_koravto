"""Read-only 1C invoice polling and independent, manager-reviewed order events."""
import asyncio
import logging
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import and_, or_, select, text
from sqlalchemy.dialects.postgresql import insert

from app.api.onec_orders import Detail, fetch_connected, parse_page
from app.core.db import SessionLocal
from app.ems.invoices import catalog_match
from app.integrations.parts import normalize_part_number
from app.models import (
    Conversation,
    Customer,
    CustomerIdentity,
    Message,
    Notification,
    OrderWarning,
    Setting,
    User,
    now,
)
from app.services.ai_config import settings
from app.services.market_country import iso_country
from app.services.market_rules import groups_for, recent_sent
from app.services.onec_customers import connection_settings
from app.services.order_dialogs import contacts, register_dialogs
from app.services.order_numbers import display_number
from app.services.outbox import emit
from app.services.parts_pricing import CATALOG
from app.services.reply_templates import render
from app.template_data.market_replies import market_cards

LOG = logging.getLogger(__name__)
POLL = "ops.order_warnings.poll"
INTERVAL = timedelta(minutes=10)
KST = ZoneInfo("Asia/Seoul")
FULL_SCAN_HOUR = 2  # Before the 03:00 database backup.
REASONS = {
    "market": "исполнение для корейского рынка, клиенту может не подойти",
    "rhd": "деталь для левого руля, клиенту может не подойти",
    "unit": "двигатель или коробка в розничном заказе. Проверьте, можем ли поставить",
}


def line_name(catalog, item):
    number = item.part.upper().strip()
    rows = catalog.execute(
        "SELECT nomenclature_type, english_name FROM articles WHERE part_number=?", (number,)
    )
    hit = catalog_match(item, {item.part.upper(): [dict(row) for row in rows]})
    name = (hit.get("english_name") or "").strip()
    return " ".join((name or item.description).split()), bool(name)


def partner(db, order, dialogs):
    emails, phones = contacts(order)
    customers = select(CustomerIdentity.customer_id).where(or_(
        and_(CustomerIdentity.type == "email", CustomerIdentity.verified,
             CustomerIdentity.value.in_(list(emails))),
        and_(CustomerIdentity.type == "phone", CustomerIdentity.value.in_(list(phones))),
    ))
    linked = select(Conversation.customer_id).where(Conversation.id.in_([d["id"] for d in dialogs]))
    return bool(db.scalar(select(Customer.id).where(
        Customer.customer_type == "partner", Customer.merged_into_id.is_(None),
        or_(Customer.id.in_(customers), Customer.id.in_(linked)),
    ).limit(1)))


def newest_whatsapp(db, dialogs):
    ids = [r["id"] for r in dialogs if r["channel"] == "whatsapp"]
    if ids:
        return db.scalar(select(Message.conversation_id).where(
            Message.conversation_id.in_(ids), Message.direction.in_(("in", "out")),
            ~Message.is_private_note, ~Message.deleted, Message.author_type != "system",
        ).order_by(Message.timeline_at.desc(), Message.id.desc()).limit(1))


def warning_lines(cfg, order, catalog, country):
    kinds = {g.key: g.kind for g in cfg.part_groups}
    for i, item in enumerate(order.items, 1):
        name, found = line_name(catalog, item)
        part = normalize_part_number(item.part)
        keys = groups_for(cfg, [name], part, found=True)
        if not found and not keys:
            keys = groups_for(cfg, [], part, found=False)
        hits = {kinds.get(key, key) for key in keys}
        for kind in REASONS:
            if kind not in hits or (kind == "market" and country == "KR"):
                continue
            if kind == "rhd" and country not in cfg.rhd_countries:
                continue
            yield dict(line=i, part=item.part.strip(), description=name, kind=kind)


def draft_body(cards, number, lines, sent):
    blocks, versions = [], {}
    for kind in ("market", "rhd"):
        group = [dict(part_no=x["part"], description=x["description"])
                 for x in lines if x["kind"] == kind]
        key = "order_warning_" + kind
        if not group or kind in sent or key not in cards:
            continue
        card = cards[key]
        body = render(key, card["body"], {"order_no": number}, [group])
        blocks.append(body.strip().split("\n\n"))
        versions[kind] = {"code": card["code"], "version": card["version"]}
    if not blocks:
        return "", {}
    if len(blocks) == 2:
        # Keep the shared greeting, order number, introduction and confirmation only once.
        if blocks[0][:3] != blocks[1][:3] or blocks[0][-1] != blocks[1][-1]:
            raise ValueError("Incompatible order warning templates")
        blocks[0][-1:-1] = blocks[1][3:-1]
    return "\n\n".join(blocks[0]) + "\n", versions


def process_order(db, cfg, order, catalog, now):
    invoice = str(order.id)
    if not cfg.order_warnings_enabled or db.get(OrderWarning, invoice):
        return
    event = OrderWarning(id=invoice, created_at=now)
    db.add(event)
    country = iso_country(order.country) or iso_country(order.country_name) or "?"
    lines = list(warning_lines(cfg, order, catalog, country))
    if not lines:
        return
    dialogs = register_dialogs(db, [order]).get(order.id, [])
    if any(x["kind"] == "unit" for x in lines) and partner(db, order, dialogs):
        lines = [x for x in lines if x["kind"] != "unit"]
    if not lines:
        return
    chat = newest_whatsapp(db, dialogs)
    sent = recent_sent(db, chat) if chat else {}
    kinds = list(dict.fromkeys(x["kind"] for x in lines))
    notes = [f'{x["part"]} — {x["description"]}: {REASONS[x["kind"]]}.' for x in lines]
    for k in kinds:
        if k in sent:
            notes.append(f"{REASONS[k].split(',')[0]} — клиент уже предупреждён {sent[k]}.")
    website = display_number(order.channel)
    try:
        body, versions = draft_body(market_cards(db), website or order.number, lines, sent)
    except ValueError:
        body, versions = "", {}
    if any(k != "unit" and k not in sent and k not in versions for k in kinds):
        notes.append("Проверьте шаблон предупреждения и свяжитесь с клиентом вручную.")
    pending = bool(body and chat)
    if pending:
        notes.append("Черновик клиенту готов.")
    elif body:
        notes.append("Связанный чат WhatsApp не найден. Текст для копирования ниже.")
    event.conversation_id, event.number = chat, order.number
    event.decision = "pending" if pending else "notice"
    event.body = body if pending else ""
    event.expires_at = now + timedelta(days=14) if pending else None
    event.basis = dict(order_number=order.number, country=country, kinds=kinds, lines=lines,
                       checked_at=now.isoformat(), templates=versions, market_added=list(versions))
    title = f"Заказ на сайте #{website}, 1С №{order.number}" if website else f"Заказ 1С №{order.number}"
    payload = dict(title=f"{title}, {country}", text="\n".join(notes),
                   order_id=invoice, order_number=order.number, conversation_id=chat,
                   copy_body=body if not chat else "", order_market=True)
    for user in db.scalars(select(User.id).where(User.active, User.role.in_(("manager", "admin")))):
        db.add(Notification(user_id=user, kind="order.market", payload=payload,
                            dedupe_key=f"order-market:{invoice}:{user}"))
    db.flush()
    return event


def reset_baseline(db):
    # Invalidate any scan already running. A re-enabled source needs a fresh
    # baseline at the next tick, even within the usual ten-minute interval.
    state = db.get(Setting, POLL)
    if state:
        state.value = {}


def lock(db):
    db.execute(text("SELECT pg_advisory_xact_lock(734020)"))


def claim(db, stamp):
    lock(db)
    if not settings(db).order_warnings_enabled:
        return
    state = db.get(Setting, POLL)
    started = state.value.get("started") if state else None
    if started and stamp - datetime.fromisoformat(started) < INTERVAL:
        return
    link, fingerprint = connection_settings(db)
    if not all(link):
        return
    if state is None:
        state = Setting(key=POLL, value={})
        db.add(state)
    previous = state.value if state.value.get("source") == fingerprint else {}
    ticket = {**previous, "source": fingerprint, "started": stamp.isoformat()}
    state.value = ticket
    db.commit()  # No DB transaction while waiting for 1C.
    return link, ticket


def nightly_slot(ticket):
    # Use the same timestamp for the scheduling decision and the receipt,
    # including when the scan finishes after the end of the hour.
    started = datetime.fromisoformat(ticket["started"]) if ticket.get("started") else now()
    local = started.astimezone(KST)
    if local.hour == FULL_SCAN_HOUR:
        return local.date().isoformat()


def scan(link, ticket, known):
    """Reconcile on activation, once a night and on unexplained count changes."""
    rows = {}
    total = None
    slot = nightly_slot(ticket)
    nightly = slot and ticket.get("last_nightly") != slot
    for page in range(1, 1_000_001):
        params = dict(page=page, page_size=100)
        result = parse_page(fetch_connected(link, params), params)
        if page == 1:
            total = result.total
        if result.total != total:
            raise ValueError("1C invoice count changed during scan")
        if not result.orders and len(rows) < total:
            raise ValueError("Incomplete 1C invoice index")
        for row in result.orders:
            if str(row.id) in rows:
                raise ValueError("1C invoice index shifted during scan")
            rows[str(row.id)] = row
        if len(rows) == total:
            return rows, total
        # A backdated insertion offset by a deletion will be found overnight.
        if (page == 1 and ticket.get("baseline") and not nightly
                and total == ticket["total"] + len(rows.keys() - known)):
            return rows, total
    raise ValueError("Incomplete 1C scan")


def poll():
    with SessionLocal() as db:
        work = claim(db, now())
        if not work:
            return
        link, ticket = work
        known = set(db.scalars(select(OrderWarning.id)))
    rows, total = scan(link, ticket, known)
    new = rows.keys() - known
    if ticket.get("baseline") and new:
        with closing(sqlite3.connect(CATALOG.as_uri() + "?mode=ro", uri=True, timeout=3)) as catalog:
            catalog.row_factory = sqlite3.Row
            for invoice in sorted(new):
                try:
                    detail = Detail.model_validate(fetch_connected(link, {"id": invoice}))
                    if str(detail.id) != invoice:
                        raise ValueError("Unexpected invoice")
                    with SessionLocal() as db:
                        lock(db)
                        if db.get(Setting, POLL).value != ticket or connection_settings(db)[1] != ticket["source"]:
                            return
                        event = process_order(db, settings(db), detail, catalog, now())
                        db.commit()
                        if event:
                            emit("tasks.changed")
                            emit("messages.changed")
                except Exception as exc:
                    # Do not log invoice details, stop other orders or advance past a failed item.
                    LOG.warning("order warning deferred: %s", type(exc).__name__)
    with SessionLocal() as db:
        lock(db)
        state = db.get(Setting, POLL)
        if state.value != ticket or connection_settings(db)[1] != ticket["source"]:
            return
        if not ticket.get("baseline") and new:
            db.execute(insert(OrderWarning).on_conflict_do_nothing(), [{"id": i} for i in new])
        if ticket.get("baseline") and new:
            remaining = new - set(db.scalars(select(OrderWarning.id).where(OrderWarning.id.in_(new))))
            if remaining:
                return
        full = len(rows) == total
        slot = nightly_slot(ticket)
        state.value = {**ticket, "baseline": ticket.get("baseline") or now().isoformat(),
                       "total": total, "full": full, "finished": now().isoformat(),
                       "last_nightly": slot if full and slot else ticket.get("last_nightly")}
        db.commit()


async def warning_loop():
    while True:
        try:
            await asyncio.to_thread(poll)
        except Exception as exc:
            LOG.warning("order warning scan deferred: %s", type(exc).__name__)
        await asyncio.sleep(20)
