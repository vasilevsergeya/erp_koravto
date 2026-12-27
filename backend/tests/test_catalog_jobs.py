"""Resumable AI catalog checks. All suppliers and model responses are synthetic."""

import asyncio
import os
import sqlite3
from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select

from app.core.db import SessionLocal
from app.integrations.parts import PartsClient
from app.models import AIDraft, Conversation, Message, now, uid
from app.services import ai, catalog_jobs, parts_pricing, sales_drafts
from app.services.assistant_mobis import draft_progress
from app.services.catalog_jobs import JOB, advance, claim, run_position, verified_facts
from app.services.draft_assembly import Decision, features
from app.services.supplier_facts import CatalogKind, outcome

FORMULA = "0.001*W+0*EXP(-W/1)"


def synthetic_client(handler, **kwargs):
    return PartsClient(
        mobis_auth=("test", "example"),
        renault_auth=("test", "example"),
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


@pytest.mark.parametrize("size,expected", [(1, "ai"), (10, "ai"), (11, "bulk"), (150, "bulk")])
def test_internal_hint_only(size, expected):
    calls = []

    async def handle(req):
        calls.append((req.url.host, req.headers.get("X-Mobis-Source")))
        return httpx.Response(200, json={}, headers={"Age": "600"})

    async def check():
        async with synthetic_client(handle) as client:
            client.assistant_source(size)
            result = await client.mobis_price("TEST")
            assert (now() - datetime.fromisoformat(result["_source_at"])).total_seconds() >= 600
            await client.mobis_availability("TEST")
            await client.renault_parts(["TEST"])
        async with synthetic_client(handle, mobis_url="https://example.invalid/") as client:
            client.assistant_source(size)
            assert await client.mobis_price("TEST") == {}

    asyncio.run(check())
    assert calls == [
        ("mobis", expected),
        ("mobis", expected),
        ("renault", None),
        ("example.invalid", None),
    ]


def test_cache_freshness_separate_for_stores_and_price():
    stamp = now()
    current = stamp.isoformat()
    old = (stamp - timedelta(minutes=45)).isoformat()
    fact = {
        "number": "A",
        "checked_at": old,
        "price_at": old,
        "stock_at": current,
        "mobis": {
            "price": {"state": "ok", "usd": "15.00"},
            "stores": {"state": "ok", "available": True},
        },
    }
    job = {
        "numbers": ["A", "B", "C"],
        "facts": {
            "A": fact,
            "B": {**fact, "number": "B", "stock_at": old},
            "C": {**fact, "number": "C", "price_at": (stamp - timedelta(hours=6)).isoformat()},
        },
    }
    first, *expired = verified_facts(job, stamp)
    assert outcome(first, 2012, 300).kind == CatalogKind.AVAILABLE
    for item in expired:
        assert "mobis" not in item and outcome(item, 2012, 300).kind == CatalogKind.CHECK_PRICE


def test_invalid_json_cannot_stall_a_position():
    checked = now()
    data = catalog_jobs.safe_fact(dict(number="A", checked_at=checked, site_usd=Decimal("10.00")))
    assert data == dict(number="A", checked_at=checked.isoformat(), site_usd="10.00")
    for bad in (object(), "broken\x00name", float("nan")):
        result = catalog_jobs.safe_fact({"number": "A", "field": bad})
        assert result["catalog_error"] and result["error_code"] == "invalid_response"


def test_transient_retries_are_deferred_and_bounded():
    job = dict(
        numbers=["X"], facts={}, attempts=0, completed=0, requests=0, pauses=0, token="initial"
    )
    fact = {"number": "X", "mobis": {"price": {"state": "error", "error_code": "http_503"}}}
    for t, delay in ((0, 15), (15, 60)):
        job = advance(job, fact, 1, t)
        assert not job["facts"] and job["due_at"] == t + delay and "token" not in job
    job = advance(job, fact, 1, 75)
    assert job["completed"] == 1 and job["requests"] == 3
    assert outcome(job["facts"]["X"], 2012, 300).kind == CatalogKind.CHECK_PRICE


def synthetic_request(size, monkeypatch, tmp_path):
    from tests.sales_acceptance import CASES, fixture

    cfg, ctx, _, _ = fixture(CASES[57])
    numbers = [f"ABC12D{num:04}" for num in range(size)]
    ctx["block"] = [dict(role="in", text="\n".join(numbers), kind="text")]
    ctx["features"] = features(ctx["block"])
    assert ctx["features"]["parts"] == numbers
    ctx["formula"] = FORMULA
    decision = Decision(
        topics=1,
        templates=[],
        rules=[],
        prohibitions=[],
        facts=["price"],
        parts=[],
        language="en",
        price_request="price_and_stock",
        orders=[],
        no_reply=False,
        delay_complaint=False,
        uncovered_topic="",
    )
    classify = AsyncMock(return_value=decision)
    monkeypatch.setattr(sales_drafts, "classify", classify)
    monkeypatch.setattr(ai, "settings", lambda db: cfg)
    monkeypatch.setattr(ai, "get_setting", lambda *args: "test")
    monkeypatch.setattr(ai, "emit", lambda *args, **kwargs: None)
    monkeypatch.setattr(ai.OpenAIAdapter, "billed", lambda *args, **kwargs: AsyncMock())
    monkeypatch.setattr(catalog_jobs, "settings", lambda db: cfg)
    monkeypatch.setattr(catalog_jobs, "enrich", AsyncMock())
    monkeypatch.setattr(catalog_jobs, "report", AsyncMock())
    database = tmp_path / "synthetic.sqlite"
    with sqlite3.connect(database) as db:
        db.execute(
            "CREATE TABLE articles(part_number, nomenclature_type, newest_year, extra_markup_krw, english_name, sale_price_usd)"
        )
        db.executemany(
            "INSERT INTO articles VALUES (?, 'MOBS', 2025, 400, 'FILTER', 42.40)",
            [(n,) for n in numbers],
        )
    from app.services.market_rules import part_catalog

    monkeypatch.setattr(sales_drafts, "part_catalog", lambda nums: part_catalog(nums, database))
    monkeypatch.setattr(parts_pricing, "CATALOG", database)
    calls = []

    async def handle(req):
        assert req.headers["X-Mobis-Source"] == ("bulk" if size > 10 else "ai")
        part, method = req.url.path.split("/")[-2:]
        calls.append((part, method))
        if len(calls) == 4:
            return httpx.Response(
                503, json={"detail": "Mobis access restricted"}, headers={"Retry-After": "120"}
            )
        if method == "price":
            return httpx.Response(
                200,
                json=dict(
                    part_number=part, price_HYUNDAI="42000", price_KIA=None, english_name="TEST"
                ),
            )
        return httpx.Response(200, json=dict(part_number=part, available=True))

    monkeypatch.setattr(catalog_jobs, "assistant_parts_client", lambda: synthetic_client(handle))
    return cfg, ctx, calls, classify, numbers


def test_bulk_classifies_once_after_resume(monkeypatch, tmp_path):
    cfg, ctx, calls, classify, numbers = synthetic_request(150, monkeypatch, tmp_path)
    ctx["_defer_catalog"] = True
    with pytest.raises(catalog_jobs.CatalogPending) as pending:
        asyncio.run(sales_drafts.assemble(AsyncMock(), cfg, ctx))
    assert not calls and classify.await_count == 1
    job = pending.value.job
    assert job["bulk"] and job["numbers"] == numbers
    for number in numbers:
        fact = {
            "number": number,
            "checked_at": now().isoformat(),
            "mobis": {
                "price": {"state": "ok", "usd": "42.00", "name": "FILTER"},
                "stores": {"state": "ok", "available": True},
            },
        }
        job = advance(job, fact, 2, now().timestamp())
    ctx["_catalog_job"] = job
    result = asyncio.run(sales_drafts.assemble(AsyncMock(), cfg, ctx))
    assert not calls and classify.await_count == 1 and job["completed"] == 150
    assert result["kind"] == "template" and all(n in result["text"] for n in numbers)
    ctx["formula"] = "0.002*W+0*EXP(-W/1)"
    with pytest.raises(catalog_jobs.CatalogPending):
        asyncio.run(sales_drafts.assemble(AsyncMock(), cfg, ctx))
    assert classify.await_count == 2


@pytest.mark.skipif(os.getenv("CRM_INTEGRATION_TEST") != "1", reason="isolated PostgreSQL")
def test_postgres_resume_after_restriction_crash_and_supersession(monkeypatch, tmp_path):
    from app.services.sales_script import activate
    from app.services.site_prices import enrich
    from tests.isolated_database import isolated_database

    def site(req):
        if req.url.path == "/search/suggest.json":
            return httpx.Response(
                200, json={"resources": {"results": {"products": [{"handle": "item"}]}}}
            )
        return httpx.Response(
            200, json={"variants": [{"sku": numbers[0] + "_MOBS", "price": 4240}]}
        )

    async def verify_site(quotes):
        await enrich(quotes, transport=httpx.MockTransport(site))

    _, ctx, calls, classify, numbers = synthetic_request(150, monkeypatch, tmp_path)
    monkeypatch.setattr(catalog_jobs, "enrich", verify_site)
    with isolated_database():
        with SessionLocal.begin() as db:
            activate(db, "general", 1, None)
            cid, channel = uid(), uid()
            db.add(Conversation(id=cid, channel_id=channel, chat_id=uid()))
            db.flush()
            message = Message(
                conversation_id=cid,
                channel_id=channel,
                external_id=uid(),
                direction="in",
                author_type="customer",
                body=ctx["block"][0]["text"],
            )
            db.add(message)
            db.flush()
            draft = ai.enqueue_draft(db, message, manual=True)
            db.flush()
            ident = draft.id

        def expire():
            with SessionLocal.begin() as db:
                row = db.get(AIDraft, ident)
                row.entities = {JOB: {**row.entities[JOB], "due_at": 0}}

        asyncio.run(ai.process_draft({}, ident))
        assert not calls and classify.await_count == 1
        assert claim(False) is None
        first = claim(True)
        assert claim(True) is None and draft_progress()[0]["state"] == "running"
        asyncio.run(run_position(first))
        asyncio.run(run_position(claim(True)))
        (progress,) = draft_progress()
        assert progress["completed"] == 1 and progress["pending"] == 149
        assert (
            progress["state"] == "paused" and progress["resume_at"] - progress["updated_at"] == 120
        )
        assert not any(n in str(progress) for n in numbers)
        assert claim(True) is None
        expire()
        crashed = claim(True)
        expire()
        recovered = claim(True)
        assert crashed[2] == recovered[2] == numbers[1] and crashed[1] != recovered[1]
        assert not catalog_jobs.checkpoint(ident, crashed[1], {}, 0)
        asyncio.run(run_position(recovered))
        for _ in numbers[2:]:
            asyncio.run(run_position(claim(True)))
        assert draft_progress()[0]["completed"] == 150 and len(calls) == 302
        with SessionLocal() as db:
            fact = db.get(AIDraft, ident).entities[JOB]["facts"][numbers[0]]
            assert fact["site_usd"] == "42.40" and fact["mobis"]["price"]["extra_markup_krw"] == 400
        asyncio.run(ai.process_draft({}, ident))
        assert not draft_progress() and classify.await_count == 1
        with SessionLocal.begin() as db:
            row = db.get(AIDraft, ident)
            assert row.state == "ready" and all(n in row.body for n in numbers)
            assert row.policy["mobis_requests"] == 302 and row.policy["manual_requested"]
            assert JOB not in row.entities and row.message_id is row.auto_at is None
            assert not db.scalar(select(Message.id).where(Message.direction == "out"))
            new = ai.enqueue_draft(db, message, manual=True)
            db.flush()
            replacement = new.id
        asyncio.run(ai.process_draft({}, replacement))
        ident = replacement
        for _ in range(3):
            assert claim(True)[2] == numbers[0]
            expire()
        assert claim(True) is None
        ticket = claim(True)
        assert ticket[2] == numbers[1]
        with SessionLocal.begin() as db:
            assert db.get(AIDraft, ident).entities[JOB]["facts"][numbers[0]]["catalog_error"]
            ai.supersede(db, cid)
        assert not catalog_jobs.checkpoint(replacement, ticket[1], {}, 0)
        assert not draft_progress() and claim(True) is None
