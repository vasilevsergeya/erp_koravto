"""One-off, bounded repair of pending drafts for unanswered Wazzup service messages."""
import argparse
import json

from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import AIDraft, Conversation, Message, now
from app.services.ai import current
from app.services.catalog_jobs import forget
from app.services.sales_drafts import incoming_messages
from app.services.wazzup_stub import NOTICE, PREFIX, stub_policy


def candidates():
    with SessionLocal() as db:
        return db.execute(
            select(Conversation.id, AIDraft.id)
            .join(AIDraft, AIDraft.conversation_id == Conversation.id)
            .join(Message, Message.id == AIDraft.inbound_id)
            .where(
                Conversation.chat_type == "whatsapp",
                Conversation.state == "waiting_us",
                Conversation.inbound_seq > Conversation.answered_seq,
                AIDraft.decision == "pending",
                AIDraft.reason != "wazzup_stub",
                Message.direction == "in", ~Message.deleted,
                Message.body.startswith(PREFIX),
            )
            .order_by(Message.timeline_at.desc(), AIDraft.created_at.desc())
        ).all()


def repair(db, cid, did, *, apply):
    chat = db.scalar(select(Conversation).where(Conversation.id == cid).with_for_update(skip_locked=True))
    if (not chat or chat.state != "waiting_us" or chat.inbound_seq <= chat.answered_seq
            or chat.chat_type != "whatsapp"):
        return False
    draft = db.scalar(select(AIDraft).where(AIDraft.id == did).with_for_update(skip_locked=True))
    if (not draft or draft.conversation_id != cid or draft.decision != "pending"
            or draft.state == "generating" or draft.reason == "wazzup_stub"
            or draft.message_id or draft.policy.get("manager_edit") or draft.final_text
            or draft.decision_input or not current(db, draft, chat)):
        return False
    _, _, incoming, stub = incoming_messages(db, chat)
    if not stub or db.scalar(incoming.with_only_columns(Message.id).limit(1)):
        return False
    if apply:
        # Apply the same deterministic outcome in place. No call to a model,
        # outbox, customer service, delivery transport or inbound counter.
        basis = {"template_titles": {}, "templates": {}, "rules": {}, "facts": [], "removed": {}}
        forget(draft)
        draft.state, draft.mode, draft.reason = "escalated", "draft", "wazzup_stub"
        draft.body, draft.manager_versions, draft.tool_calls = "", {}, []
        draft.auto_at, draft.lease_until, draft.updated_at = None, None, now()
        draft.policy = {
            "manual_requested": bool(draft.policy.get("manual_requested")),
            "kind": "human", "passed": False, "reasons": [draft.reason],
            "basis": basis, **stub_policy(basis),
        }
        chat.needs_human, chat.human_reason = True, NOTICE
    return True


def backfill(*, apply=False):
    selected = set()
    for cid, did in candidates():
        if cid in selected:
            continue
        with SessionLocal.begin() as db:
            if repair(db, cid, did, apply=apply):
                selected.add(cid)
        if len(selected) == 50:
            break
    return {"updated" if apply else "eligible": len(selected)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    print(json.dumps(backfill(apply=parser.parse_args().apply)))
