"""Recognise Wazzup phone echoes at ingestion. No template or AI config dependency."""

import argparse
import json
from collections import Counter, defaultdict, deque
from datetime import timedelta

from sqlalchemy import select, update

from app.models import Conversation, Message, Setting

AUTO = "whatsapp_auto"
PHONE = "employee_phone"
PREFIX_KEY = "wazzup.auto_reply_prefixes"
DEFAULTS = (
    "Thank you for your message! Our team is currently out of the office",
    "Hello! Thank you for contacting us. Unfortunately, we are unable to receive WhatsApp calls on this number.",
)
WINDOW = timedelta(days=7)


def normalized(body):
    return " ".join((body or "").casefold().split())


def prefixes(db):
    # Read on each new phone message, including after an operator changes the list.
    row = db.get(Setting, PREFIX_KEY)
    values = row.value.get("value") if row and not row.is_secret else None
    if not isinstance(values, list) or not all(isinstance(s, str) for s in values):
        values = DEFAULTS
    return tuple(value for item in values if (value := normalized(item)))


def phone_rows():
    return (
        select(Message.id, Message.conversation_id, Message.created_at, Message.body, Message.author_type)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(
            Conversation.chat_type == "whatsapp",
            Message.direction == "out",
            Message.author_type.in_((PHONE, AUTO)),
        )
    )


def is_auto(db, message):
    # Wazzup's structure_lock serializes ingestion across chats. Previous items
    # from the same webhook are already flushed. Do not look at response latency.
    body = normalized(message.body)
    if not body:
        return False
    if body.startswith(prefixes(db)):
        return True
    if len(body) < 40:
        return False
    other = phone_rows().where(
        Message.created_at.between(message.created_at - WINDOW, message.created_at),
        Message.conversation_id != message.conversation_id,
    )
    chats = set()
    for row in db.execute(other):
        if normalized(row.body) == body:
            chats.add(row.conversation_id)
            if len(chats) == 2:
                return True
    return False


def backfill(db, *, apply=True):
    """Replay once in message order. Already marked rows remain evidence, never targets."""
    from app.services.customers import structure_lock

    if apply:
        structure_lock(db)
    starts = prefixes(db)
    recent = deque()
    seen = defaultdict(Counter)
    totals = dict(prefix=0, repeated=0, already=0, unmarked=0)
    ids = []
    query = phone_rows().order_by(Message.created_at, Message.id)
    for row in db.execute(query.execution_options(yield_per=500)):
        while recent and recent[0][0] < row.created_at - WINDOW:
            _, old, chat = recent.popleft()
            counts = seen[old]
            counts[chat] -= 1
            if not counts[chat]:
                del counts[chat]
            if not counts:
                del seen[old]
        body = normalized(row.body)
        if row.author_type == AUTO:
            totals["already"] += 1
        elif body and body.startswith(starts):
            totals["prefix"] += 1
            ids.append(row.id)
        else:
            totals["unmarked"] += 1
            # Keep the original all-length repeat count for comparison only.
            if body and len(seen[body]) - (row.conversation_id in seen[body]) >= 2:
                totals["repeated"] += 1
        if body:
            seen[body][row.conversation_id] += 1
            recent.append((row.created_at, body, row.conversation_id))
    if apply and ids:
        for i in range(0, len(ids), 500):
            db.execute(
                update(Message)
                .where(Message.id.in_(ids[i : i + 500]), Message.author_type == PHONE)
                .values(author_type=AUTO)
                .execution_options(synchronize_session="fetch")
            )
    return totals


def main():
    from app.core.db import SessionLocal
    from app.core.settings import put_setting

    parser = argparse.ArgumentParser()
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--apply", action="store_true")
    action.add_argument("--set-prefixes", type=json.loads, metavar="JSON_ARRAY")
    args = parser.parse_args()
    with SessionLocal.begin() as db:
        if args.set_prefixes is not None:
            values = args.set_prefixes
            if not isinstance(values, list) or not all(
                isinstance(s, str) and normalized(s) for s in values
            ):
                parser.error("Expected a JSON array of nonblank strings")
            put_setting(db, PREFIX_KEY, values, False, None)
            result = {"prefixes": len(values)}
        else:
            result = backfill(db, apply=args.apply)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
