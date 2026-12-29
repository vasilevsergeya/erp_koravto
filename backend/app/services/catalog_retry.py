"""One serial, non-destructive second look after a real supplier recovery."""

import asyncio
import logging
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.core.db import SessionLocal
from app.models import AIDraft, Conversation, IntegrationHealth, now, uid

STATE = "catalog_retry"
WATCH = "watch_catalog"
TRIED = "retried_catalog"


def watch(db, row):
    """Tie drafts to one outage. Successful calls cannot open further batches on their own."""
    db.execute(insert(IntegrationHealth).values(name=STATE).on_conflict_do_nothing())
    health = db.get(IntegrationHealth, STATE, with_for_update=True)
    state = dict(health.details)
    if "incident" not in state:
        state.update(incident=uid(), since=now().timestamp())
        health.details = state
    row.entities = {**row.entities, WATCH: state["incident"]}


def pending():
    with SessionLocal() as db:
        state = db.get(IntegrationHealth, STATE)
        if not state or "incident" not in state.details:
            return {}
        catalog = db.get(IntegrationHealth, "catalog")
        success = catalog and catalog.details.get("last_success_at")
        return {
            **state.details,
            "live": bool(
                success and datetime.fromisoformat(success).timestamp() > state.details["since"]
            ),
        }


def signal(incident, paused, success):
    with SessionLocal.begin() as db:
        health = db.get(IntegrationHealth, STATE, with_for_update=True)
        if not health or health.details.get("incident") != incident:
            return
        state = dict(health.details)
        if paused:
            state["paused"] = True
        elif success or state.pop("paused", False):
            state.pop("incident")
            state.pop("paused", None)
            state.update(batch=incident, remaining=50)
        health.details = state


async def observe(pool):
    """API has read access to the dispatcher. Never send test requests or change its settings."""
    while True:
        try:
            state = await asyncio.to_thread(pending)
            if state:
                paused = (await pool("list"))["dispatcher"]["paused"]
                success = state["live"]
                if not paused and not success:
                    for result in ("ok", "empty"):
                        page = await pool(
                            "history",
                            phase="request",
                            result=result,
                            since=state["since"],
                            limit=20,
                        )
                        if any(item["operation"] != "check" for item in page["items"]):
                            success = True
                            break
                await asyncio.to_thread(signal, state["incident"], paused, success)
        except Exception as exc:
            logging.getLogger("crm").warning(
                "catalog.observe", extra={"error_type": type(exc).__name__}
            )
        await asyncio.sleep(10)


def eligible(row, conversation):
    return bool(
        row
        and row.decision == "pending"
        and row.state == "ready"
        and row.policy.get("retry_numbers")
        and not row.policy.get("manager_edit")
        and not (
            row.message_id
            or row.decided_at
            or row.decision_input
            or row.final_text
            or row.final_manager_text
            or row.auto_at
        )
        and conversation
        and conversation.state == "waiting_us"
        and conversation.ai_mode != "off"
        and (not conversation.inbound_seq or conversation.inbound_seq > conversation.answered_seq)
    )


def claim():
    from app.services.ai import current

    with SessionLocal.begin() as db:
        health = db.get(IntegrationHealth, STATE, with_for_update=True)
        if not health or not health.details.get("remaining"):
            return None
        state = dict(health.details)
        rows = db.scalars(
            select(AIDraft)
            .where(
                AIDraft.decision == "pending",
                AIDraft.state == "ready",
                AIDraft.entities[WATCH].as_string() == state["batch"],
            )
            .order_by(AIDraft.created_at.desc())
            .limit(50)
            .with_for_update(skip_locked=True)
        )
        for row in rows:
            conversation = db.get(Conversation, row.conversation_id)
            row.entities = {k: v for k, v in row.entities.items() if k != WATCH}
            if not eligible(row, conversation) or not current(db, row, conversation):
                continue
            row.entities = {**row.entities, TRIED: True}
            health.details = {**state, "remaining": state["remaining"] - 1}
            return row.id
        health.details = {**state, "remaining": 0}
    return None


async def retry_loop():
    from app.services.ai import process_draft

    while True:
        try:
            ident = await asyncio.to_thread(claim)
            if ident:
                async with asyncio.timeout(900):
                    await process_draft({}, ident, retry=True)
                continue
        except Exception as exc:
            logging.getLogger("crm").warning(
                "catalog.retry", extra={"error_type": type(exc).__name__}
            )
        await asyncio.sleep(5)
