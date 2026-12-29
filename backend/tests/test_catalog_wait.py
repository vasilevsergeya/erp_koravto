"""Decisions 43 and 44. No external supplier or messaging transport."""

import asyncio
import os
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from app.core.db import SessionLocal
from app.models import AIDraft, Conversation, Message, now, uid
from app.services import ai, catalog_jobs, catalog_retry, sales_drafts
from app.services.catalog_jobs import JOB, advance, verified_facts
from app.services.catalog_notes import diagnostics
from app.services.supplier_facts import outcome
from tests.fitment_acceptance import CHECKS
from tests.test_catalog_jobs import synthetic_client, synthetic_request
from tests.test_sales_0030 import codes, draft

START = now()


def job(count=1, minutes=30):
    return dict(
        numbers=[f"ABC12D{i:04}" for i in range(count)],
        facts={},
        attempts=0,
        completed=0,
        requests=0,
        pauses=0,
        started_at=START.timestamp(),
        wait_minutes=minutes,
    )


def row(n, code="", price="42.00"):
    price = (
        dict(state="error", error_code=code) if code else dict(state="ok", usd=price, name="FILTER")
    )
    return dict(
        number=n,
        checked_at=START.isoformat(),
        mobis=dict(price=price, stores=dict(state="ok", available=True)),
    )


@pytest.mark.parametrize("minutes", [30, 10])
def test_284_288_limit(minutes):
    j = job(minutes=minutes)
    n = j["numbers"][0]
    for elapsed in (0, minutes * 60 - 2, minutes * 60):
        j = advance(j, row(n, "mobis_blocked"), 1, START.timestamp() + elapsed)
        assert j["due_at"] <= START.timestamp() + minutes * 60
    fact = j["facts"][n]
    assert fact["error_code"] == "wait_limit" and fact["last_error_code"] == "mobis_blocked"
    note = diagnostics([outcome(fact, 2012, 300)], [fact])
    assert f"не отвечал {minutes} минут" in note["manager_note"] and note["retry_numbers"] == [n]


def test_285_success_before_timeout():
    j = job()
    n = j["numbers"][0]
    j = advance(j, row(n, "mobis_no_proxies"), 1, START.timestamp())
    j = advance(j, row(n), 2, START.timestamp() + 600)
    assert "last_failure" not in j and j["completed"] == 1


@pytest.mark.parametrize("size", [4, 40])
def test_286_287_do_not_lose_good_rows(size):
    j = job(size)
    for i, n in enumerate(j["numbers"]):
        j = advance(
            j,
            row(n, "mobis_blocked" if size == 4 and i == 2 else ""),
            1,
            START.timestamp() + i * (950 if size == 4 else 54),
        )
        if j["completed"] == size:
            break
    facts = verified_facts(j, START + timedelta(minutes=36))
    answers = [outcome(f, 2012, 300) for f in facts]
    assert sum(a.kind == 1 for a in answers) == (2 if size == 4 else 40)
    notes = diagnostics(answers, facts)
    assert notes.get("retry_numbers", []) == (j["numbers"][2:] if size == 4 else [])


def test_289_293_grouping_and_priority():
    j = job(5)
    a, b, c, d, e = j["numbers"]
    for delta in (0, 15, 75):
        j = advance(j, row(a, "transport_error"), 1, START.timestamp() + delta)
    facts = [
        j["facts"][a],
        row(b, price=None),
        dict(
            number=c,
            mobis=dict(price=dict(state="ok"), stores=dict(state="ok", available=False)),
            mobs_catalog=dict(found=False),
            renault=dict(state="not_found"),
        ),
        dict(
            number=d,
            mobis=dict(price=dict(state="ok", usd="900"), stores=dict(state="ok", available=False)),
            mobs_catalog=dict(found=True, year=2020),
        ),
        row(e),
    ]
    answers = [outcome(f, 2012, 300) for f in facts]
    assert [a.kind for a in answers] == [6, 6, 5, 3, 1]
    result = diagnostics(answers, facts)
    lines = result["manager_note"].splitlines()
    assert len(lines) == 4 and "минут" not in lines[0]
    assert all(
        [n for n in j["numbers"] if n in line] == [expected]
        for line, expected in zip(lines, (a, b, c, d), strict=True)
    )
    assert result["human_reason"] == f"Mobis не ответил, проверьте вручную: {a}"
    assert codes(draft(c, kinds=[5])) == ["T62"]
    assert codes(draft(d, kinds=[3])) == ["T60"]


@pytest.mark.skipif(os.getenv("CRM_INTEGRATION_TEST") != "1", reason="isolated PostgreSQL")
@pytest.mark.parametrize("action", ["new", "answered", "recover", "edited", "error"])
def test_294_297_timeout_and_recovery(monkeypatch, tmp_path, action):
    import httpx

    from tests.isolated_database import isolated_database

    cfg, ctx, _, _, numbers = synthetic_request(1, monkeypatch, tmp_path)
    monkeypatch.setattr(sales_drafts, "collect", lambda *args: ctx)
    monkeypatch.setattr(sales_drafts, "enrich", AsyncMock())

    async def blocked(req):
        return httpx.Response(503, json={"detail": "Mobis access restricted"})

    monkeypatch.setattr(catalog_jobs, "assistant_parts_client", lambda: synthetic_client(blocked))
    with isolated_database():
        with SessionLocal.begin() as db:
            cid, channel = uid(), uid()
            db.add(Conversation(id=cid, channel_id=channel, chat_id=uid()))
            db.flush()
            m = Message(
                conversation_id=cid,
                channel_id=channel,
                external_id=uid(),
                direction="in",
                author_type="customer",
                body=ctx["block"][0]["text"],
            )
            db.add(m)
            db.flush()
            draft = ai.enqueue_draft(db, m)
            db.flush()
            ident = draft.id
        asyncio.run(ai.process_draft({}, ident))
        asyncio.run(catalog_jobs.run_position(catalog_jobs.claim(False)))
        with SessionLocal.begin() as db:
            d = db.get(AIDraft, ident)
            assert d.policy["catalog_deadline"] - d.policy["catalog_started_at"] == 1800
            d.entities = {
                JOB: {**d.entities[JOB], "due_at": 0, "started_at": now().timestamp() - 1801}
            }
            if action in ("new", "answered"):
                latest = Message(
                    conversation_id=cid,
                    channel_id=channel,
                    external_id=uid(),
                    direction="in" if action == "new" else "out",
                    body="Test",
                    author_type="customer" if action == "new" else "manager",
                )
                db.add(latest)
                db.flush()
                if action == "new":
                    replacement = ai.enqueue_draft(db, latest)
                    assert "catalog_started_at" not in (replacement.policy or {})
        assert catalog_jobs.claim(False) is None
        asyncio.run(ai.process_draft({}, ident))
        with SessionLocal.begin() as db:
            d = db.get(AIDraft, ident)
            if action in ("new", "answered"):
                assert not d.body and d.decision == "superseded"
                return
            assert d.state == "ready" and d.auto_at is None
            assert list(d.policy["basis"]["templates"]) == ["T63"]
            assert "30 минут" in d.policy["manager_note"]
            assert db.get(Conversation, cid).human_reason.startswith("Mobis не ответил")
            old = d.body
            if action == "edited":
                d.policy = {**d.policy, "manager_edit": True}
        incident = catalog_retry.pending()["incident"]
        catalog_retry.signal(incident, True, False)
        catalog_retry.signal(incident, False, False)
        ticket = catalog_retry.claim()
        assert ticket == (None if action == "edited" else ident)
        if ticket:

            async def simulated(adapter, cfg, ctx, **kw):
                async def lookup(*args):
                    return [row(numbers[0], "transport_error" if action == "error" else "")]

                return await original(adapter, cfg, ctx, lookup=lookup)

            original = sales_drafts.assemble
            monkeypatch.setattr(sales_drafts, "assemble", simulated)
            asyncio.run(ai.process_draft({}, ticket, retry=True))
        assert catalog_retry.claim() is None
        with SessionLocal() as db:
            d = db.get(AIDraft, ident)
            assert d.auto_at is d.message_id is None
            assert (d.body != old) == (action == "recover")
            assert bool(db.get(Conversation, cid).human_reason) == (action != "recover")


@pytest.mark.parametrize("case", CHECKS, ids=lambda c: str(c["id"]))
def test_298_309_fitment(case):
    for manual in (False, True):
        for facts in ([], ["compatibility"]):
            if case["id"] == 300 and facts:
                continue
            result = draft(case["message"], general={"facts": facts}, manual=manual)
            assert result["kind"] == case["kind"]
            assert codes(result) == case["codes"]
            if case["id"] in (298, 299):
                assert result["human_reason"] == "Совместимость: проверьте по VIN"
                assert (
                    "987" in result["manager_note"]
                    and "сверьте номер" not in result["manager_note"]
                )
            if case["id"] == 300:
                assert "Клиент прислал VIN" in result["manager_note"]
            if not case["codes"]:
                assert result["reason"] == "missing_compatibility"
    assert codes(draft("Does this match?", general={"facts": ["compatibility"]})) == ["T36"]
