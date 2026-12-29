"""Resumable supplier checks stored with a pending draft, outside the single ARQ AI slot."""

import asyncio
import configparser
import json
import logging
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import AIDraft, Conversation, now, uid
from app.services.ai_config import settings
from app.services.catalog_health import failure, report
from app.services.catalog_quotes import REQUEST_SECONDS, SUPPLIER_ATTEMPTS, assistant_parts_client
from app.services.draft_usage import DraftUsage, current_usage
from app.services.parts_pricing import SaleFormula
from app.services.site_prices import enrich
from app.services.supplier_facts import fetch_part

JOB = "catalog_job_v1"
# Price + stock + occasional Renault fallback, one attempt each, then site enrichment.
ROW_TIMEOUT = REQUEST_SECONDS * 3 + 15
LEASE = ROW_TIMEOUT + 30
PAUSED = {"mobis_paused", "mobis_blocked", "mobis_no_proxies", "http_401", "http_403", "http_429"}
TRANSIENT = {
    "transport_error",
    "http_408",
    "http_425",
    "http_500",
    "http_502",
    "http_503",
    "http_504",
    "mobis_proxy_unavailable",
    "mobis_attempts_exhausted",
}


class CatalogPending(Exception):
    """Stop draft assembly until supplier facts are ready for this exact input."""

    def __init__(self, context, classification, signature):
        super().__init__("checking_catalog")
        numbers = list(dict.fromkeys(context["features"]["parts"]))
        self.job = {
            "numbers": numbers,
            "bulk": len(numbers) > 10,
            "formula": context["formula"],
            "signature": signature,
            "classification": classification.model_dump(mode="json"),
            "facts": {},
            "completed": 0,
            "attempts": 0,
            "due_at": 0,
            "requests": 0,
            "pauses": 0,
        }


def _json_value(value):
    if isinstance(value, Decimal) and value.is_finite():
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError("unsupported catalog field")


def safe_fact(fact):
    """Keep supplier data JSONB-compatible. Bad data must never wedge a list."""
    try:
        payload = json.dumps(fact, default=_json_value, allow_nan=False, ensure_ascii=False)
        if r"\u0000" not in payload:
            return json.loads(payload.encode("utf-8"))
    except (ValueError, TypeError):
        pass
    return dict(
        number=fact["number"],
        checked_at=now().isoformat(),
        catalog_error=True,
        error_code="invalid_response",
    )


def forget(row):
    if JOB in row.entities:
        row.entities = {k: v for k, v in row.entities.items() if k != JOB}


def schedule(draft_id, job):
    with SessionLocal.begin() as db:
        row = db.get(AIDraft, draft_id, with_for_update=True)
        if not row or row.decision != "pending" or row.state != "generating":
            return
        # A follow-up may refer only to positions from a previous quote.
        # Its parts first become known after classification.
        if "catalog_started_at" not in row.policy:
            from app.services.ai import checking_catalog

            checking_catalog(row, settings(db))
        job.update(started_at=row.policy["catalog_started_at"],
                   wait_minutes=row.policy["catalog_wait_minutes"])
        row.entities = {**row.entities, JOB: job}
        # A null ARQ lease means the catalog owns this draft. Per-position leases
        # are in the checkpoint, so ARQ recovery cannot expire a waiting list.
        row.lease_until, row.auto_at = None, None
        row.reason, row.updated_at = "checking_catalog", now()


def claim(bulk):
    """Claim one position, oldest updated draft first. Never hold a lock over HTTP."""
    from app.services.ai import current

    stamp = now()
    data = AIDraft.entities[JOB]
    with SessionLocal.begin() as db:
        row = db.scalar(
            select(AIDraft)
            .where(
                AIDraft.decision == "pending",
                AIDraft.state == "generating",
                AIDraft.reason == "checking_catalog",
                AIDraft.lease_until.is_(None),
                data["bulk"].as_boolean() == bulk,
                data["due_at"].as_float() <= stamp.timestamp(),
            )
            .order_by(AIDraft.updated_at, AIDraft.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if row is None:
            return None
        conversation = db.get(Conversation, row.conversation_id)
        if not conversation or not current(db, row, conversation):
            row.decision, row.reason = "superseded", "new_message"
            forget(row)
            return None
        cfg = settings(db)
        if (
            not cfg.enabled
            or conversation.ai_mode == "off"
            or (
                conversation.chat_type == "email"
                and not cfg.auto_prepare_email
                and not row.policy.get("manual_requested")
            )
        ):
            row.state, row.reason = "disabled", ""
            forget(row)
            return None
        job = row.entities[JOB]
        if job.get("last_failure") and stamp.timestamp() >= deadline(job):
            row.entities = {**row.entities, JOB: time_out(job, stamp.timestamp())}
            row.state, row.updated_at = "queued", stamp
            return None
        number = next(n for n in job["numbers"] if n not in job["facts"])
        # A previous process may have stopped before its commit. Allow two
        # recoveries of a leased position, then record it as unverified. A bad
        # record cannot repeatedly send requests for the rest of the draft.
        interrupted = job.get("interrupted", 0) + int(bool(job.get("token")))
        if interrupted > 2:
            _write(
                row,
                job,
                dict(
                    number=number,
                    checked_at=stamp.isoformat(),
                    catalog_error=True,
                    error_code="interrupted",
                ),
                0,
            )
            return None
        token = uid()
        row.entities = {
            **row.entities,
            JOB: {
                **job,
                "token": token,
                "interrupted": interrupted,
                "due_at": stamp.timestamp() + LEASE,
            },
        }
        row.updated_at = stamp
        return row.id, token, number, job["formula"], len(job["numbers"])


def deadline(job):
    return job.get("started_at", float("inf")) + 60 * job.get("wait_minutes", 30)


def time_out(job, timestamp):
    facts = dict(job["facts"])
    for number in job["numbers"]:
        if number not in facts:
            facts[number] = dict(
                number=number, checked_at=datetime.fromtimestamp(timestamp, timezone.utc).isoformat(),
                catalog_error=True, error_code="wait_limit", wait_minutes=job["wait_minutes"],
                last_error_code=job["last_failure"], failed_source=job.get("failed_source", "mobis"),
            )
    return {**job, "facts": facts, "completed": len(facts), "due_at": 0}


def advance(job, fact, requests, timestamp):
    """Checkpoint only a finished position. A supplier pause never consumes a retry."""
    job = {**job, "requests": job["requests"] + requests, "due_at": 0}
    job.pop("token", None)
    job.pop("interrupted", None)
    error = next((r for r in fact.get("mobis", {}).values() if r.get("state") == "error"), {})
    renault = not error and fact.get("renault", {}).get("state") == "error"
    if renault:
        error = fact["renault"]
    code = error.get("error_code") or fact.get("error_code")
    job.pop("last_failure", None)
    if code in PAUSED | TRANSIENT and timestamp >= deadline(job):
        return time_out(dict(job, last_failure=code, failed_source="renault" if renault else "mobis"), timestamp)
    limit = SUPPLIER_ATTEMPTS - 1 if renault else 2
    if not renault and code in PAUSED:
        job["pauses"] += 1
        delay = 30 if code == "mobis_no_proxies" else 5
        job["due_at"] = timestamp + max(delay, error.get("retry_after") or 300)
    elif (code in TRANSIENT or (renault and code == "http_429")) and job["attempts"] < limit:
        delay = min(60, 2 ** job["attempts"]) if renault else (15, 60)[job["attempts"]]
        job["attempts"] += 1
        job["due_at"] = timestamp + max(delay, error.get("retry_after", 0))
    else:
        job["facts"] = {**job["facts"], fact["number"]: fact}
        job["completed"] = len(job["facts"])
        job["attempts"] = 0
    if job["due_at"]:
        job.update(last_failure=code, failed_source="renault" if renault else "mobis",
                   due_at=min(job["due_at"], deadline(job)))
    return job


def _write(row, job, fact, requests):
    row.updated_at = now()
    job = advance(job, fact, requests, row.updated_at.timestamp())
    row.entities = {**row.entities, JOB: job}
    if job["completed"] == len(job["numbers"]):
        # The normal ARQ reconciliation enqueues one final assembly. It rechecks
        # the latest inbound, settings, script versions and manual-only flow.
        row.state = "queued"


def checkpoint(draft_id, token, fact, requests):
    with SessionLocal.begin() as db:
        row = db.get(AIDraft, draft_id, with_for_update=True)
        if not row or row.decision != "pending" or row.state != "generating":
            return False
        job = row.entities.get(JOB)
        if not job or job.get("token") != token:
            return False  # Superseded, or another worker recovered our expired lease.
        _write(row, job, fact, requests)
        return True


def verified_facts(job, stamp):
    """Do not publish an expired observation or endlessly recheck a long list."""
    result = []
    for number in job["numbers"]:
        fact = job["facts"][number]
        if "mobis" in fact and not failure(fact):
            price_at = datetime.fromisoformat(fact.get("price_at", fact["checked_at"]))
            stock_at = datetime.fromisoformat(fact.get("stock_at", fact["checked_at"]))
            price_lifetime = 21600 if fact["mobis"]["price"].get("usd") else 10800
            # A fresh stock observation must not expire while this job checks later rows.
            # Older external cache entries still have the original 30 minute lifetime.
            age = (stamp - stock_at).total_seconds()
            same_job = stock_at.timestamp() >= job.get("started_at", float("inf"))
            if (
                age < 0 or (age >= 1800 and not same_job)
                or not 0 <= (stamp - price_at).total_seconds() < price_lifetime
            ):
                fact = dict(
                    number=number,
                    checked_at=fact["checked_at"],
                    catalog_error=True,
                    error_code="expired",
                )
        result.append(fact)
    return result


async def run_position(ticket):
    draft_id, token, number, expression, count = ticket
    usage = DraftUsage(draft_id)
    marker = current_usage.set(usage)
    try:
        try:
            async with asyncio.timeout(ROW_TIMEOUT), assistant_parts_client() as client:
                client.assistant_source(count)
                # MOBIS owns the shared cache and admission policy. No AI-only cache.
                fact = await fetch_part(client, number, SaleFormula.parse(expression), durable=True)
                if not failure(fact):
                    await enrich([fact])
        except TimeoutError:
            fact = dict(
                number=number,
                checked_at=now().isoformat(),
                catalog_error=True,
                error_code="batch_timeout",
            )
        except (OSError, configparser.Error, ValueError):
            fact = dict(
                number=number,
                checked_at=now().isoformat(),
                catalog_error=True,
                error_code="catalog_config",
            )
        fact = safe_fact(fact)
        if await asyncio.to_thread(checkpoint, draft_id, token, fact, usage.requests):
            await report([failure(fact)])
    finally:
        current_usage.reset(marker)


async def catalog_loop(*, bulk):
    """One bounded lane for short inquiries and one for bulk lists per assistant."""
    while True:
        try:
            ticket = await asyncio.to_thread(claim, bulk)
            if ticket:
                await run_position(ticket)
                continue
        except Exception as exc:
            # The current row's expiring lease makes an interrupted check recoverable.
            logging.getLogger("crm").warning(
                "catalog.job", extra={"error_type": type(exc).__name__}
            )
        await asyncio.sleep(2)
