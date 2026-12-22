"""One-way 1C transition. The committed sent event doubles as a durable retry record."""

import json
import logging
from uuid import UUID

import httpx
from sqlalchemy import text

from app.core.db import SessionLocal
from app.integrations.onec import OneCError, customer_endpoint
from app.services.onec_customers import connection_settings
from app.services.procurement_progress import allocation_history, invoice_lines

log = logging.getLogger(__name__)


def invoice_lock(db, invoice):
    db.execute(text("SELECT pg_advisory_xact_lock(31561,hashtext(:id))"), {"id": str(invoice)})


def still_covered(payload, history):
    # Compare each article/type separately. Drafts never count, even when free == 0.
    needs = {}
    for item in payload["items"]:
        key = (item["part"].strip().upper(), (item["kind_name"] or item["kind"]).strip().upper())
        needs[key] = needs.get(key, 0) + item["qty"]
    return bool(needs) and all(
        sum(
            entry["asked"] - entry["refused"]
            for entry in history.get(key, [])
            if entry["stage"] == "sent"
        ) >= qty
        for key, qty in needs.items()
    )


def waiting_payload(order, history):
    if (
        order.status != "Заказ принят"
        or order.closed or order.returns
        or order.receipt_status != "ok" or order.extra_received
        or any(
            line["blocked"] or not line["type_code"] or line["onec"]
            for line in invoice_lines(order).values()
        )
    ):
        return None
    payload = {
        "id": str(order.id),
        "number": order.number,
        "items": [
            dict(part=i.part, kind=i.kind, kind_name=i.kind_name, qty=int(i.qty))
            for i in order.items
        ],
    }
    return payload if still_covered(payload, history) else None


def send_waiting(db, payload):
    try:
        (base, username, password), _ = connection_settings(db)
        if not all((base, username, password)):
            return "Не настроено подключение к 1С"
        url = customer_endpoint(base).rsplit("/", 1)[0] + "/procurement-waiting"
        with httpx.Client(
            auth=(username, password), trust_env=False, follow_redirects=False,
            timeout=httpx.Timeout(6, connect=3),
        ) as client:
            response = client.post(url, json=payload)
        if response.status_code in (401, 403):
            return "Проверьте права на изменение накладных в 1С"
        if response.status_code in (404, 405):
            return "Проверьте наличие накладной и обновите расширение «Коравто» в 1С"
        if response.status_code == 409:
            return "В 1С изменились заказ, статус или приёмка. Сверьте накладную"
        response.raise_for_status()
        result = response.json()
        if (isinstance(result, dict) and result.get("procurement_waiting") is True
                and str(result.get("id")).lower() == payload["id"]
                and result.get("number") == payload["number"]):
            return ""
    except (httpx.HTTPError, OneCError, ValueError):
        pass
    return "1С не подтвердила смену статуса"


def sync_records(db, key):
    # Only invoices selected by the server at the time of the sent transition.
    intents = db.scalar(text("""
        SELECT data->'waiting' FROM supply_event
        WHERE request_id=:key AND action='sent' ORDER BY id DESC LIMIT 1
    """), {"key": key}) or []
    if not intents:
        return []
    latest = dict(db.execute(text("""
        SELECT DISTINCT ON (data->>'id') data->>'id', data
        FROM supply_event WHERE request_id=:key AND action='waiting'
        ORDER BY data->>'id', (data->>'state' IN ('synced','obsolete')) DESC, id DESC
    """), {"key": key}).all())
    return [(payload, latest.get(payload["id"], {})) for payload in intents]


def sync_summary(db, key):
    return [
        dict(number=p["number"], state=last.get("state", "pending"), error=last.get("error", ""))
        for p, last in sync_records(db, key)
    ]


def sync_waiting(key, actor_id):
    with SessionLocal() as db:
        records = sync_records(db, key)
        db.commit()
        for payload, last in records:
            if last.get("state") in ("synced", "obsolete"):
                continue
            try:
                invoice = UUID(payload["id"])
                invoice_lock(db, invoice)
                # The request may have been deleted after this job was queued.
                # Deletion takes this same invoice lock before releasing allocations.
                if not db.scalar(text("""
                    SELECT 1 FROM supply_request WHERE id=:key AND stage='sent'
                """), {"key": key}):
                    db.rollback()
                    return
                # Concurrent retries serialize with each other and supplier refusals.
                done = db.scalar(text("""
                    SELECT 1 FROM supply_event WHERE request_id=:key AND action='waiting'
                    AND data->>'id'=:invoice AND data->>'state' IN ('synced','obsolete') LIMIT 1
                """), {"key": key, "invoice": payload["id"]})
                if done:
                    db.commit()
                    continue
                if still_covered(payload, allocation_history(db, invoice)):
                    error = send_waiting(db, payload)
                    state = "failed" if error else "synced"
                else:
                    state, error = "obsolete", "После отказа поставщика требуется дозакупка"
                db.execute(text("""
                    INSERT INTO supply_event(request_id,actor,action,data)
                    VALUES (:key,:actor,'waiting',CAST(:data AS jsonb))
                """), dict(key=key, actor=actor_id, data=json.dumps(
                    dict(id=payload["id"], state=state, error=error)
                )))
                db.commit()
            except Exception:
                db.rollback()
                log.exception("Procurement status pending for supply request %s", key)
