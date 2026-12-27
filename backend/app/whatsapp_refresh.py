"""One-off refresh of pre-0039 drafts. Preview by default. Never enqueue a message."""

import argparse
import json
import time
from collections import Counter
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text
from sqlalchemy.orm import load_only

from app.core.db import SessionLocal
from app.core.settings import redis_client
from app.models import AIDraft, AIUsage, Conversation, Setting, now
from app.services.ai import current, queue_inbound
from app.services.ai_config import ORDER_WORK_STATUSES, settings
from app.services.assistant_mobis import _PAUSE
from app.template_data.market_replies import market_cards

RECEIPT = "ops.whatsapp_refresh.0039"
KST = ZoneInfo("Asia/Seoul")
LIMIT = 300
# Rank the newest 300 first. Among those, do likely non-catalogue questions
# first so a supplier outage does not block unrelated work.
CANDIDATES = text("""
WITH latest AS (
  SELECT DISTINCT ON (conversation_id)
    conversation_id, id, created_at, deleted, author_type,
    body ~ '[[:alnum:]]{4}[- ]?[0-9][[:alnum:]]{4}|[0-9]{5}' AS possible_part
  FROM messages
  WHERE direction='in' AND NOT is_private_note
    AND created_at >= CURRENT_TIMESTAMP - interval '14 days'
    AND (:cid='' OR conversation_id=:cid)
  ORDER BY conversation_id, created_at DESC, id DESC
)
SELECT c.id, i.id AS inbound_id, d.id AS draft_id,
       (i.possible_part OR d.policy->'basis'->'facts' @> '[{"source":"Mobis"}]'::jsonb
        OR d.policy ? 'catalog_error_numbers' AND d.policy->'catalog_error_numbers' != '[]'::jsonb)
        IS TRUE AS parts
FROM latest i JOIN conversations c ON c.id=i.conversation_id
JOIN ai_drafts d ON d.conversation_id=c.id AND d.decision='pending'
WHERE c.chat_type='whatsapp' AND c.state='waiting_us' AND c.ai_mode!='off'
  AND c.inbound_seq>c.answered_seq AND i.author_type='customer' AND NOT i.deleted
  AND i.id=d.inbound_id AND d.created_at<:cutoff AND d.state IN ('ready','escalated','off')
  AND d.message_id IS NULL AND d.decided_by IS NULL AND d.decided_at IS NULL
  AND d.auto_at IS NULL AND d.final_text='' AND d.final_manager_text=''
  AND d.decision_input='{}'::jsonb
  AND NOT EXISTS (SELECT 1 FROM ai_drafts x WHERE x.conversation_id=c.id
                  AND x.id<>d.id AND x.decision='pending')
  AND NOT EXISTS (
    SELECT 1 FROM messages m WHERE m.conversation_id=c.id AND m.direction='out'
      AND m.author_type IN ('user','ai','employee_phone','manager','admin','employee')
      AND (m.status IN ('sending','queued') OR
        (NOT m.is_private_note AND NOT m.deleted AND m.status!='cancelled'
         AND COALESCE(m.provider_at,m.sent_at,m.created_at)>=i.created_at))
  )
ORDER BY i.created_at DESC, c.id
""")


def night(stamp):
    t = stamp.astimezone(KST)
    return t.hour < 10 or (t.hour, t.minute) >= (20, 30)


def candidates(db, cutoff, cid=""):
    return db.execute(CANDIDATES, dict(cutoff=cutoff, cid=cid)).all()


def allowed(db):
    cfg = settings(db)
    return (cfg.enabled and cfg.order_status_enabled and cfg.order_delay_days == 21
            and set(cfg.order_work_statuses) == ORDER_WORK_STATUSES
            and "5–15 business days" in market_cards(db)["order_processing"]["body"])


def initialize(db, cutoff, apply):
    if apply:
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k,0))"), {"k": RECEIPT})
    if db.get(Setting, RECEIPT):
        return "already_applied", []
    rows = candidates(db, cutoff)
    selected = sorted(rows[:LIMIT], key=lambda r: r.parts)
    if apply:
        if not night(now()) or not allowed(db) or cutoff > now():
            return "not_ready", []
        db.add(Setting(key=RECEIPT, value=dict(
            total=len(rows), old=[r.draft_id for r in selected], attempts=[], results={},
            status="running", cutoff=cutoff.isoformat(),
        )))
        db.flush()
    return len(rows), selected


def spend(db, data):
    ids = [x[1] for x in data["attempts"]]
    return db.scalar(select(func.coalesce(func.sum(AIUsage.cost_usd), 0)).where(AIUsage.draft_id.in_(ids)))


def enqueue(db, row, cutoff):
    receipt = db.get(Setting, RECEIPT, with_for_update=True)
    data = receipt.value
    if data["status"] != "running" or row.draft_id not in data["old"] or row.draft_id in data["results"]:
        return
    if sum(old == row.draft_id for old, _ in data["attempts"]) >= 2:
        return
    db.get(Conversation, row.id, with_for_update=True)
    prev = db.get(AIDraft, row.draft_id, with_for_update=True)
    if (not prev or candidates(db, cutoff, row.id) != [row]
            or not current(db, prev, db.get(Conversation, row.id))):
        return
    original = prev.reason
    draft = queue_inbound(db, row.id)
    db.flush()
    # Keep the original reason in its original row for safe restoration.
    prev.reason = original
    receipt.value = {**data, "attempts": [*data["attempts"], [prev.id, draft.id]]}
    return draft.id


def finish(db, row, ident):
    receipt = db.get(Setting, RECEIPT, with_for_update=True)
    data = receipt.value
    chat = db.get(Conversation, row.id, with_for_update=True)
    draft = db.get(AIDraft, ident, with_for_update=True)
    if draft.decision == "pending" and draft.state in ("queued", "generating"):
        return
    paused = bool(draft.policy.get("mobis_pauses") or draft.policy.get("mobis_skipped"))
    failed = draft.state not in ("ready", "escalated", "off")
    retry = False
    if draft.decision == "pending" and (paused or failed):
        old = db.get(AIDraft, row.draft_id, with_for_update=True)
        if (old.decision == "superseded" and old.inbound_id == draft.inbound_id
                and draft.message_id is None and not draft.decided_by and not draft.decision_input
                and not draft.final_text and not draft.final_manager_text
                and chat.state == "waiting_us" and chat.inbound_seq > chat.answered_seq
                and current(db, old, chat) and current(db, draft, chat)):
            draft.decision, old.decision = "superseded", "pending"
            draft.updated_at = old.updated_at = now()
            retry = paused and sum(x[0] == old.id for x in data["attempts"]) == 1
    elif draft.decision == "pending":
        receipt.value = {**data, "results": {**data["results"], row.draft_id: ident}}
    return paused, retry, failed, draft.policy.get("mobis_requests", 0), spend(db, data)


def report(db):
    receipt = db.get(Setting, RECEIPT)
    if not receipt:
        return {"status": "not_started"}
    data = receipt.value
    available = market_cards(db)
    order = {available[k]["code"] for k in ("order_processing", "order_partial", "order_ready")}
    ids = set(data["old"]) | {i for _, i in data["attempts"]}
    query = select(AIDraft).where(AIDraft.id.in_(ids)).options(
        load_only(AIDraft.id, AIDraft.policy, AIDraft.state, AIDraft.message_id)
    )
    drafts = {d.id: d for d in db.scalars(query)}
    before, after, extras = Counter(), Counter(), Counter()
    for old in data["old"]:
        orig = drafts[old]
        before[orig.policy.get("kind") or orig.state] += 1
        final = drafts[data["results"].get(old, old)]
        after[final.policy.get("kind") or final.state] += 1
        if final is orig:
            continue
        basis = final.policy.get("basis", {})
        extras.update(basis.get("market_added", []))
        if final.policy.get("kind") == "template":
            codes = set(basis.get("templates", {}))
            extras["units"] += int(available["units"]["code"] in codes)
            extras["order"] += int(bool(order & codes))
            extras["T71"] += int("T71" in codes)
    attempts = [drafts[i] for _, i in data["attempts"]]
    return dict(status=data["status"], total=data["total"], selected=len(data["old"]),
                attempted=len({o for o, _ in data["attempts"]}), attempts=len(attempts),
                updated=len(data["results"]), before=before, after=after, extras=extras,
                requests=sum(d.policy.get("mobis_requests", 0) for d in attempts),
                pauses=sum(d.policy.get("mobis_pauses", 0) for d in attempts),
                outgoing=sum(d.message_id is not None for d in attempts),
                cost_usd=format(spend(db, data), ".8f"))


def run(rows, cutoff):
    streak = 0
    next_part = 0.0
    for row in rows:
        for attempt in range(2):
            while True:
                if not night(now()):
                    return "daytime"
                ttl = redis_client.ttl(_PAUSE)
                if ttl == -1:
                    return "unknown_pause"
                wait = max(ttl + 1, next_part - time.monotonic())
                if wait <= 0:
                    break
                time.sleep(min(wait, 30))
            with SessionLocal.begin() as db:
                if not allowed(db) or not night(now()):
                    return "settings_or_time_changed"
                if spend(db, db.get(Setting, RECEIPT).value) >= Decimal(2):
                    return "budget"
                ident = enqueue(db, row, cutoff)
            if not ident:
                break
            started = time.monotonic()
            while True:
                time.sleep(1)
                with SessionLocal.begin() as db:
                    result = finish(db, row, ident)
                if result:
                    break
                if time.monotonic() - started > 950:
                    return "worker_timeout"
            paused, retry, failed, requests, cost = result
            if requests or row.parts:
                next_part = started + 18
            if paused:
                streak += 1
            elif requests:
                streak = 0
            with SessionLocal() as db:
                print(json.dumps(report(db)), flush=True)
            if failed:
                return "worker_failure"
            if cost >= Decimal(2):
                return "budget"
            if streak >= 3:
                return "three_pauses"
            if not retry:
                break
    return "completed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cutoff", type=datetime.fromisoformat)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--report", action="store_true")
    args = parser.parse_args()
    with SessionLocal.begin() as db:
        if not args.apply:
            db.execute(text("SET TRANSACTION READ ONLY"))
        if args.report:
            print(json.dumps(report(db)))
            return
        if not args.cutoff or not args.cutoff.tzinfo:
            parser.error("Provide the release time with an explicit UTC offset")
        total, rows = initialize(db, args.cutoff, args.apply)
        print(json.dumps({"eligible": total, "selected": len(rows),
                          "possible_parts": sum(r.parts for r in rows)}), flush=True)
    if args.apply and isinstance(total, int):
        status = run(rows, args.cutoff)
        with SessionLocal.begin() as db:
            receipt = db.get(Setting, RECEIPT, with_for_update=True)
            receipt.value = {**receipt.value, "status": status}
            print(json.dumps(report(db)), flush=True)


if __name__ == "__main__":
    main()
