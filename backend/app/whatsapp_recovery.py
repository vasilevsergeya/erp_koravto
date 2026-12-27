"""One-time draft recovery after the phone-message backfill. Default: count only."""

import argparse
import json
from collections import Counter

from sqlalchemy import func, select, text

from app.core.db import SessionLocal
from app.models import AIDraft, AIUsage, Conversation, Setting
from app.services.ai import queue_inbound

RECEIPT = "ops.whatsapp_recovery.20261225"
LIMIT = 300

# Match latest_inbound and the inbox's pending-first draft order. Discard a deleted
# latest message rather than reviving an earlier one. A phone auto-reply is not
# among the authors who can disqualify a conversation.
CANDIDATES = text("""
    WITH latest AS (
      SELECT DISTINCT ON (conversation_id)
             conversation_id, id, created_at, deleted, author_type
      FROM messages
      WHERE direction='in' AND NOT is_private_note
        AND created_at >= CURRENT_TIMESTAMP - interval '7 days'
      ORDER BY conversation_id, created_at DESC, id DESC
    )
    SELECT c.id, i.id AS inbound_id, d.id AS draft_id
    FROM latest i JOIN conversations c ON c.id=i.conversation_id
    JOIN LATERAL (
      SELECT id, decision, reason FROM ai_drafts WHERE conversation_id=c.id
      ORDER BY (decision='pending') DESC, created_at DESC, id DESC LIMIT 1
    ) d ON true
    WHERE c.chat_type='whatsapp' AND c.state='waiting_us'
      AND i.author_type='customer' AND NOT i.deleted
      AND ((d.decision='superseded' AND d.reason='manual_reply')
           OR (d.decision='pending' AND d.reason='empty_customer_block'))
      AND NOT EXISTS (
        SELECT 1 FROM messages m WHERE m.conversation_id=c.id
          AND m.direction='out' AND NOT m.is_private_note AND NOT m.deleted
          AND m.author_type IN ('user','ai','employee_phone','manager','admin','employee')
          AND m.status!='cancelled'
          AND COALESCE(m.provider_at,m.sent_at,m.created_at) >= i.created_at
      )
    ORDER BY c.id
""")


def report(db, ids):
    states = Counter()
    outcomes = Counter()
    for state, decision, kind in db.execute(
        select(AIDraft.state, AIDraft.decision, AIDraft.policy["kind"].astext)
        .where(AIDraft.id.in_(ids))
    ):
        states[state] += 1
        outcomes["superseded" if decision == "superseded" else kind or state] += 1
    usage = db.execute(
        select(
            func.count(),
            func.sum(AIUsage.tokens_in),
            func.sum(AIUsage.tokens_out),
            func.sum(AIUsage.cost_usd),
            func.count().filter(AIUsage.error == "unknown_price"),
        ).where(AIUsage.draft_id.in_(ids))
    ).one()
    return {
        "chats": len(ids),
        "states": states,
        "outcomes": outcomes,
        "calls": usage[0],
        "tokens_in": usage[1] or 0,
        "tokens_out": usage[2] or 0,
        "cost_usd": format(usage[3] or 0, ".8f"),
        "unpriced": usage[4],
    }


def recover(db, *, apply=False, report_only=False):
    if apply:
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k,0))"), {"k": RECEIPT})
    receipt = db.get(Setting, RECEIPT)
    if receipt is not None:
        return {"status": "already_applied", **report(db, receipt.value["value"])}
    if report_only:
        return {"status": "not_applied"}
    rows = db.execute(CANDIDATES).all()
    if len(rows) > LIMIT:
        return {"status": "over_limit", "chats": len(rows)}
    if not apply:
        return {"status": "preview", "chats": len(rows)}

    # Lock in the same order as the inbox. Never skip locked chats, truncate
    # the batch, or act on a stale preview after waiting for another writer.
    db.scalars(
        select(Conversation.id).where(Conversation.id.in_([r.id for r in rows]))
        .order_by(Conversation.id).with_for_update()
    ).all()
    db.scalars(
        select(AIDraft.id).where(AIDraft.id.in_([r.draft_id for r in rows]))
        .order_by(AIDraft.id).with_for_update()
    ).all()
    checked = db.execute(CANDIDATES).all()
    if rows != checked:
        status = "over_limit" if len(checked) > LIMIT else "selection_changed"
        return {"status": status, "chats": len(checked)}

    # The assistant's normal recovery loop picks up queued rows after commit.
    # Keep the receipt and all draft IDs in that same transaction.
    drafts = [queue_inbound(db, r.id) for r in rows]
    db.flush()
    ids = [draft.id for draft in drafts]
    db.add(Setting(key=RECEIPT, value={"value": ids}))
    db.flush()
    return {"status": "applied", "chats": len(ids)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--report", action="store_true")
    args = parser.parse_args()
    with SessionLocal.begin() as db:
        if not args.apply:
            db.execute(text("SET TRANSACTION READ ONLY"))
        result = recover(db, apply=args.apply, report_only=args.report)
    print(json.dumps(result, sort_keys=True))
    return 2 if result["status"] in ("over_limit", "selection_changed") else 0


if __name__ == "__main__":
    raise SystemExit(main())
