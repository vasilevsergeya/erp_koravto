"""No production connections. Exercise the draft lookup with simulated suppliers."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import httpx
import pytest
from redis import RedisError

from app.integrations.parts import PartsClient
from app.services import assistant_mobis as memo
from app.services import catalog_health
from app.services import supplier_facts as facts
from app.services.parts_pricing import SaleFormula

FORMULA = SaleFormula.parse("0.001*W+0*EXP(-W/1)")


class MemoryRedis:
    def __init__(self):
        self.data = {}
        self.ttl = {}

    def mget(self, keys):
        return [self.data.get(k) for k in keys]

    def set(self, key, value, *, ex):
        self.data[key] = value
        self.ttl[key] = ex


@pytest.fixture
def catalog(monkeypatch, tmp_path):
    import sqlite3

    from app.services import parts_pricing

    path = tmp_path / "parts.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE articles(part_number, nomenclature_type, newest_year, extra_markup_krw)")
        db.execute("INSERT INTO articles VALUES('SA01','MOBS',2025,200)")
    monkeypatch.setattr(parts_pricing, "CATALOG", path)
    cache = MemoryRedis()
    monkeypatch.setattr(memo, "_local_pause_until", 0.0)
    monkeypatch.setattr(memo, "redis_client", cache)
    monkeypatch.setattr(catalog_health, "report", AsyncMock())
    requests = []
    replies = {}
    busy = False

    async def handle(req):
        nonlocal busy
        assert not busy, "Supplier requests overlapped"
        busy = True
        try:
            await asyncio.sleep(0)
            if req.url.host == "renault":
                part, = json.loads(req.content)["part_numbers"]
                requests.append((part, "renault"))
                return replies[part, "renault"]
            assert req.url.host == "mobis"
            assert req.headers["authorization"].startswith("Basic ")
            part, method = req.url.path.split("/")[-2:]
            prefix = "/api/v1/" if method == "price" else "/internal/assistant/"
            assert req.url.path == f"{prefix}parts/{part}/{method}"
            assert method in {"price", "availability"}
            requests.append((part, method))
            if (part, method) in replies:
                return replies[part, method]
            if method == "price":
                return httpx.Response(200, json=dict(
                    part_number=part, price_HYUNDAI="8500", price_KIA="9000", english_name="FILTER"
                ))
            return httpx.Response(200, json={"part_number": part, "available": True})
        finally:
            busy = False

    def client():
        return PartsClient(mobis_auth=("test", "example"), renault_auth=("test", "example"),
                           transport=httpx.MockTransport(handle))

    monkeypatch.setattr(facts, "assistant_parts_client", client)
    return cache, requests, replies


def fetch(numbers, formula=FORMULA):
    return asyncio.run(facts.fetch_parts(numbers, formula))


def test_sequential_normalized_reissue_reprices_and_keeps_source_time(catalog):
    cache, seen, _ = catalog
    first = fetch(["SA-01", "sb 02", "sa01"])
    assert [r["number"] for r in first] == ["SA01", "SB02", "SA01"]
    assert seen == [("SA01", "price"), ("SA01", "availability"),
                    ("SB02", "price"), ("SB02", "availability")]
    assert first[0]["mobis"]["price"]["usd"] == "9.20"
    assert set(cache.ttl.values()) == {1800}
    assert all("usd" not in v and "markup" not in v for v in cache.data.values())
    seen.clear()
    rows = fetch(["SA01", "SB02"], SaleFormula.parse("0.002*W+0*EXP(-W/1)"))
    assert not seen
    assert rows[0]["checked_at"] == first[0]["checked_at"]
    assert rows[0]["mobis"]["price"]["usd"] == "18.40"
    assert catalog_health.report.await_count == 2


@pytest.mark.parametrize("method", ["price", "availability"])
@pytest.mark.parametrize("status,detail", [
    (503, "Mobis access restricted"), (503, "Assigned proxy unavailable"),
    (503, "No available proxies"), (503, "Five failed attempts for this lookup"),
    (401, "Unauthorized"), (403, "Forbidden"), (429, "Too many requests"),
])
def test_one_refusal_stops_list_and_next_draft_uses_only_cache(catalog, method, status, detail):
    cache, seen, replies = catalog
    replies["SB02", method] = httpx.Response(status, json={"detail": detail})
    first, blocked, skipped = fetch(["SA01", "SB02", "SC03"])
    assert seen[-1] == ("SB02", method) and seen.count(("SB02", method)) == 1
    assert first["mobis"]["stores"]["available"]
    assert facts.outcome(blocked, 2012, 300).kind == facts.CatalogKind.CHECK_PRICE
    assert skipped["error_code"] == "mobis_paused"
    assert facts.outcome(skipped, 2012, 300).kind == facts.CatalogKind.CHECK_PRICE
    assert catalog_health.report.await_count == 2
    assert cache.ttl[memo._PAUSE] == 300
    seen.clear()
    replies.clear()
    rows = fetch(["SC03", "SA01", "SB02"])
    assert not seen and rows[1]["cached"] and rows[0]["catalog_error"] and rows[2]["catalog_error"]
    assert catalog_health.report.await_count == 2
    del cache.data[memo._PAUSE]
    fetch(["SA01", "SB02", "SC03"])
    assert seen == [("SB02", "price"), ("SB02", "availability"),
                    ("SC03", "price"), ("SC03", "availability")]


@pytest.mark.parametrize("invalid", ["expired", "wrong_part", "corrupt", "bad_stock"])
def test_expired_or_invalid_cache_is_not_trusted(catalog, invalid):
    cache, seen, _ = catalog
    fetch(["SA01"])
    key = next(iter(cache.data))
    item = json.loads(cache.data[key])
    if invalid == "expired":
        item["checked_at"] = (datetime.now(timezone.utc) - timedelta(minutes=31)).isoformat()
    if invalid == "wrong_part":
        item["part_number"] = "SB02"
    if invalid == "bad_stock":
        item["available"] = "False"
    cache.data[key] = "corrupt" if invalid == "corrupt" else json.dumps(item)
    seen.clear()
    fetch(["SA01"])
    assert len(seen) == 2


def test_cache_outage_cannot_bypass_list_stop(catalog, monkeypatch):
    cache, seen, replies = catalog

    def fail(*args, **kwargs):
        raise RedisError()

    monkeypatch.setattr(cache, "mget", fail)
    monkeypatch.setattr(cache, "set", fail)
    replies["SB02", "price"] = httpx.Response(503, json={"detail": "Mobis access restricted"})
    rows = fetch(["SA01", "SB02", "SC03"])
    assert seen == [("SA01", "price"), ("SA01", "availability"), ("SB02", "price")]
    assert rows[-1]["error_code"] == "mobis_paused"
    seen.clear()
    assert fetch(["SC03"])[0]["error_code"] == "mobis_paused"
    assert not seen


def test_large_draft_reissue_only_checks_new_items(catalog):
    _, seen, _ = catalog
    parts = [f"ABC{n:06}" for n in range(124)]
    first = fetch(parts)
    assert len(seen) == 248
    assert [r["number"] for r in first] == parts
    seen.clear()
    second = fetch([*reversed(parts), "NEW01"])
    assert seen == [("NEW01", "price"), ("NEW01", "availability")]
    assert all(r["cached"] for r in second[:-1])
    assert second[0]["checked_at"] == first[-1]["checked_at"]


def test_invalid_availability_is_not_cached_or_absent(catalog):
    cache, seen, replies = catalog
    replies["SA01", "availability"] = httpx.Response(200, json={"part_number": "SA01", "available": 0})
    row, = fetch(["SA01"])
    assert not cache.data
    assert facts.outcome(row, 2012, 300).kind == facts.CatalogKind.CHECK_PRICE
    assert len(seen) == 2


def test_draft_usage_counts_http_calls_and_isolates_cache_and_pauses(catalog):
    from app.services.draft_usage import DraftUsage, current_usage

    cache, seen, replies = catalog
    replies["SB02", "price"] = httpx.Response(503, json={"detail": "No available proxies"})
    first, following = DraftUsage("first"), DraftUsage("following")
    token = current_usage.set(first)
    try:
        fetch(["SA01", "SB02", "SC03"])
        current_usage.set(following)
        fetch(["SA01", "SC03"])
    finally:
        current_usage.reset(token)
    assert first.requests == len(seen) == 3
    assert (first.pauses, following.pauses, following.requests, following.skipped) == (1, 0, 0, True)
    assert current_usage.get() is None


@pytest.mark.parametrize("method", ["price", "availability"])
@pytest.mark.parametrize("durable", [False, True])
def test_individual_denial_only_marks_one_part(catalog, monkeypatch, method, durable):
    from app.services import catalog_jobs as jobs

    cache, seen, replies = catalog
    replies["SB02", method] = httpx.Response(503, json={"detail": "Mobis request denied"})
    replies["R.100", "renault"] = httpx.Response(
        200, json={"items": [{"part_number": "R.100", "price": "12000", "stock": 1}]}
    )
    numbers = ["SB02", "R.100", "SC03"]
    if durable:
        job = dict(numbers=numbers, facts={}, attempts=0, completed=0, requests=0, pauses=0)

        def checkpoint(draft_id, token, fact, requests):
            nonlocal job
            job = jobs.advance(job, fact, requests, 1000)
            assert job["due_at"] == job["attempts"] == job["pauses"] == 0
            return True

        monkeypatch.setattr(jobs, "assistant_parts_client", facts.assistant_parts_client)
        monkeypatch.setattr(jobs, "checkpoint", checkpoint)
        monkeypatch.setattr(jobs, "report", AsyncMock())
        monkeypatch.setattr(jobs, "enrich", AsyncMock())
        for number in job["numbers"]:
            ticket = ("draft", "lease", number, "0.001*W+0*EXP(-W/1)", len(numbers))
            asyncio.run(jobs.run_position(ticket))
            assert number in job["facts"]
        assert job["completed"] == len(numbers) and job["requests"] == len(seen) - 1
        denied, renault, following = job["facts"].values()
        monitor = jobs.report
    else:
        denied, renault, following = fetch(numbers)
        monitor = catalog_health.report

    expected = [("SB02", "price")]
    if method == "availability":
        expected.append(("SB02", "availability"))
    assert seen == [*expected, ("R.100", "renault"), ("SC03", "price"), ("SC03", "availability")]
    assert memo._PAUSE not in cache.data
    field = "price" if method == "price" else "stores"
    assert denied["mobis"][field] == {"state": "error", "error_code": "mobis_request_denied"}
    if method == "availability":
        assert denied["mobis"]["price"]["state"] == "ok"
    assert facts.outcome(denied, 2012, 300).kind == facts.CatalogKind.CHECK_PRICE
    assert facts.outcome(renault, 2012, 300).kind == facts.CatalogKind.AVAILABLE
    assert facts.outcome(following, 2012, 300).kind == facts.CatalogKind.AVAILABLE
    code = field + "_mobis_request_denied"
    assert [call.args[0] for call in monitor.await_args_list] == [[code], [None], [None]]
    state = catalog_health.update({}, code, "t0")
    assert "требует проверки" in state["last_error_label"] and "warning" not in state
    assert catalog_health.update(state, None, "t1")["failures"] == 0


@pytest.mark.parametrize("detail,pauses,attempts", [
    ("Mobis access restricted", 1, 0), ("No available proxies", 1, 0),
    ("Sale pricing unavailable", 0, 1),
])
def test_shared_and_temporary_failures_still_respect_retry_after(catalog, detail, pauses, attempts):
    from app.services.catalog_jobs import advance

    _, seen, replies = catalog
    replies["SB02", "price"] = httpx.Response(
        503, json={"detail": detail}, headers={"Retry-After": "720"}
    )

    async def lookup():
        async with facts.assistant_parts_client() as client:
            return await facts.fetch_part(client, "SB02", FORMULA, durable=True)

    job = dict(numbers=["SB02"], facts={}, attempts=0, completed=0, requests=0, pauses=0)
    job = advance(job, asyncio.run(lookup()), 1, 1000)
    assert seen == [("SB02", "price")] and not job["facts"]
    assert (job["due_at"], job["pauses"], job["attempts"]) == (1720, pauses, attempts)
