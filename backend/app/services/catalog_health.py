"""Catalog incident state is shared by assistant replicas and survives restarts."""

import asyncio
import logging
import sqlite3

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.core.db import SessionLocal
from app.models import IntegrationHealth, Notification, User, now, uid
from app.services.ai_config import settings
from app.services.outbox import emit
from app.services.parts_pricing import catalog_articles


def failure(fact):
    if fact.get("catalog_error"):
        return fact.get("error_code", "catalog_unavailable")
    for source, item in [*fact.get("mobis", {}).items(), ("renault", fact.get("renault", {}))]:
        if item.get("state") == "error":
            return source + "_" + item.get("error_code", "error")
    return None


def update(state, code, timestamp, *, probe=False):
    state = dict(state)
    if probe:
        state["readable"] = not code
        state["probe_at"] = timestamp
    if code:
        state.update(last_error_at=timestamp, last_error_code=code)
        if code in {"price_mobis_proxy_unavailable", "stores_mobis_proxy_unavailable"}:
            state["last_error_label"] = "Назначенный прокси MOBIS недоступен"
        elif code in {"price_mobis_request_denied", "stores_mobis_request_denied"}:
            state["last_error_label"] = "MOBIS отклонил запрос. Артикул требует проверки"
        else:
            state.pop("last_error_label", None)
        if code == "catalog_unavailable":
            state["readable"] = False
        if not probe:
            state["failures"] = state.get("failures", 0) + 1
    elif not probe:
        state.update(last_success_at=timestamp, failures=0, readable=True)
    if state.get("readable") is False:
        state["warning"] = "Каталог не читается. Проверьте файл и данные номенклатуры."
    elif state.get("failures", 0) >= 5:
        state["warning"] = "Пять или более проверок каталога подряд завершились ошибкой."
    else:
        state.pop("warning", None)
        state.pop("incident", None)
    return state


def record(codes, *, probe=False):
    if not codes:
        return
    notified = False
    with SessionLocal.begin() as db:
        db.execute(insert(IntegrationHealth).values(name="catalog").on_conflict_do_nothing())
        row = db.get(IntegrationHealth, "catalog", with_for_update=True)
        assert row is not None  # The upsert above holds the catalog row in this transaction.
        for code in codes:
            row.checked_at = now()
            state = update(row.details, code, row.checked_at.isoformat(), probe=probe)
            if code:
                logging.getLogger("crm").warning("catalog.check", extra={"error_type": code})
            if state.get("warning") and not state.get("incident"):
                duty = settings(db).duty_user_id
                user = db.get(User, duty) if duty else None
                if not user or not user.active:
                    user = db.scalar(
                        select(User)
                        .where(User.active, User.role == "admin")
                        .order_by(User.id)
                        .limit(1)
                    )
                if user:
                    state["incident"] = uid()
                    detail = state["last_error_code"]
                    if state.get("last_error_label"):
                        detail = f"{state['last_error_label']} ({detail})"
                    db.add(
                        Notification(
                            user_id=user.id,
                            kind="integration.alert",
                            dedupe_key="catalog:" + state["incident"],
                            payload={
                                "title": "Каталог запчастей",
                                "text": state["warning"] + " " + detail,
                            },
                        )
                    )
                    notified = True
            row.details = state
    emit("integrations.changed")
    if notified:
        emit("notifications.changed")


async def report(codes, *, probe=False):
    try:
        await asyncio.to_thread(record, codes, probe=probe)
    except Exception as error:
        logging.getLogger("crm").warning(
            "catalog.monitor", extra={"error_type": type(error).__name__}
        )


async def monitor():
    while True:
        try:
            # Exercise the actual read-only connection and column names, even when idle.
            await asyncio.to_thread(catalog_articles, "")
        except (OSError, sqlite3.Error, TypeError, ValueError):
            await report(["catalog_unavailable"], probe=True)
        else:
            await report([None], probe=True)
        await asyncio.sleep(60)
