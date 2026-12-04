"""Reserve a conservative upper bound before network I/O; settle under the same DB lock."""

import json
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert

from app.core.db import SessionLocal
from app.integrations.openai import AIError
from app.models import AIUsage, Notification, User, now, uid
from app.services.ai_config import settings

MILLION = Decimal(1000000)


def lock_month(db):
    db.execute(text("SELECT pg_advisory_xact_lock(734064)"))
    local = now().astimezone(ZoneInfo("Asia/Seoul"))
    return datetime(local.year, local.month, 1, tzinfo=local.tzinfo)


def warn(db, start):
    for user in db.scalars(select(User.id).where(User.active, User.role == "admin")):
        db.execute(
            insert(Notification)
            .values(
                id=uid(),
                user_id=user,
                kind="ai.budget",
                payload={"title": "Лимит AI", "text": "Израсходовано 80% месячного лимита AI."},
                dedupe_key=f"ai-budget-80:{start.date()}:{user}",
                created_at=now(),
            )
            .on_conflict_do_nothing(index_elements=["dedupe_key"])
        )


def reserve(body):
    with SessionLocal.begin() as db:
        start = lock_month(db)
        cfg = settings(db)
        rate = cfg.rates.get(body["model"])
        if not rate:
            raise AIError("unknown_price")
        rin, rout = map(lambda n: Decimal(str(n)), rate)
        # One token per UTF-8 byte is an upper bound; include protocol overhead.
        input_bound = len(json.dumps(body, ensure_ascii=False).encode()) + 256
        amount = (input_bound * rin + int(body.get("max_output_tokens", 0)) * rout) / MILLION
        spent = db.scalar(
            select(func.coalesce(func.sum(AIUsage.cost_usd), 0)).where(AIUsage.created_at >= start)
        )
        holds = db.scalar(
            text("SELECT coalesce(sum(amount),0) FROM ai_budget_reservations WHERE month=:month"),
            {"month": start.date()},
        )
        limit = Decimal(str(cfg.monthly_limit))
        if not limit or spent + holds + amount > limit:
            raise AIError("monthly_budget")
        ident = uid()
        db.execute(
            text("INSERT INTO ai_budget_reservations(id,month,amount) VALUES (:id,:month,:amount)"),
            {"id": ident, "month": start.date(), "amount": amount},
        )
        return ident, start, rin, rout, limit


def settle(hold, draft_id, model, purpose, usage, error, uncertain=False):
    ident, start, rin, rout, limit = hold
    with SessionLocal.begin() as db:
        lock_month(db)
        amount = db.scalar(
            text("SELECT amount FROM ai_budget_reservations WHERE id=:id FOR UPDATE"), {"id": ident}
        )
        if amount is None:
            return
        ti = int(usage.get("input_tokens", usage.get("prompt_tokens", 0)) or 0)
        to = int(usage.get("output_tokens", 0) or 0)
        cost = amount if uncertain else (rin * ti + rout * to) / MILLION
        db.add(
            AIUsage(
                draft_id=draft_id,
                model=model,
                purpose=purpose,
                tokens_in=ti,
                tokens_out=to,
                cost_usd=cost,
                error=error,
                created_at=start if now().astimezone(start.tzinfo).month != start.month else now(),
            )
        )
        db.flush()
        db.execute(text("DELETE FROM ai_budget_reservations WHERE id=:id"), {"id": ident})
        spent = db.scalar(
            select(func.coalesce(func.sum(AIUsage.cost_usd), 0)).where(AIUsage.created_at >= start)
        )
        if spent >= limit * Decimal(".8"):
            warn(db, start)
