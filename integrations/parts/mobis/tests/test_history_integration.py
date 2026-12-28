"""Exercise the API, HTTP hooks, SQLite journal and both local sockets offline."""

import hashlib
import json
import socket
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from mobis_api import main


def history(root, channel="admin", **filters):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(3)
        sock.connect(str(root / channel / "pool.sock"))
        sock.sendall(json.dumps({"op": "history", **filters}).encode() + b"\n")
        with sock.makefile("rb") as stream:
            response = json.loads(stream.readline())
    if channel == "stock":
        assert response["status"] == 422 and "data" not in response
        return
    assert response["status"] == 200 and response["data"]["dropped"] == 0
    return response["data"]["items"]


@pytest.fixture
def api(tmp_path, monkeypatch):
    for channel in ("admin", "stock"):
        (tmp_path / channel).mkdir()
    monkeypatch.setenv("MOBIS_POOL_DIR", str(tmp_path))
    monkeypatch.delenv("ERP_MOBIS_PRICING_URL", raising=False)
    settings = replace(
        main.settings,
        proxies=tuple(f"http://tester:synthetic@proxy.invalid:{8000 + i}" for i in range(20)),
        global_interval_seconds=0,
        proxy_min_interval_seconds=0,
        mobis_base_url="https://catalog.invalid",
        auth_username="synthetic-user",
        auth_password="synthetic-pass",
    )
    monkeypatch.setattr(main, "settings", settings)
    calls = []

    def supplier(request):
        calls.append(request)
        number = request.url.params.get("inText")
        if number == "DENY200":
            return httpx.Response(200, text='<input id="black" value="Y">private-body')
        if number == "DENY403":
            return httpx.Response(403, text="private-body")
        if number:
            return httpx.Response(
                200,
                text=f"<table><tr><td>{number}</td><td>Test</td><td>3450</td></tr></table>",
            )
        return httpx.Response(200, text='<div class="nodata">no results</div>')

    # Keep the actual client hooks. Only replace the transport, never contacting a supplier.
    original = httpx.AsyncClient

    def offline(**kwargs):
        kwargs.pop("proxy", None)
        return original(transport=httpx.MockTransport(supplier), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", offline)
    with TestClient(main.app, base_url="http://mobis:8000") as client:
        client.auth = (settings.auth_username, settings.auth_password)
        yield client, calls


def test_admin_history_tracks_real_origin_and_cache(api, tmp_path):
    client, calls = api
    path = "/api/v1/parts/12345-ab678/price?brand=KIA"
    # A caller on the public route cannot self-identify as an internal AI worker.
    headers = {"Host": "erp.example", "X-Mobis-Source": "bulk"}
    assert client.get(path, headers=headers).status_code == 200
    rows = history(tmp_path, source="public")
    assert [r["phase"] for r in rows] == ["request", "warmup"]
    assert len({r["request_id"] for r in rows}) == 1
    for row in rows:
        assert row["part_number"] == "12345AB678" and row["brand"] == "KIA"
        assert row["operation"] == "price" and row["source"] == "public"
        assert row["proxy_id"] == 1 and row["http_status"] == 200
        assert row["finished_at"] >= row["started_at"] > 0
    assert len(calls) == 2
    assert client.get(path, headers={"X-Mobis-Source": "bulk"}).status_code == 200
    (cached,) = history(tmp_path, source="bulk")
    assert cached["phase"] == "cache" and cached["http_status"] is None
    assert cached["request_id"] != rows[0]["request_id"] and len(calls) == 2

    for kind, number in [("ai", "ITEM100"), ("bulk", "ITEM101")]:
        h = {"X-Mobis-Source": kind}
        assert client.get(f"/api/v1/parts/{number}/price", headers=h).status_code == 200
        result = client.get(f"/internal/assistant/parts/{number}/availability", headers=h)
        assert result.status_code == 200 and result.json()["available"] is False
        rows = history(tmp_path, source=kind, part_number=number, phase="request")
        assert len(rows) == 4 and len({r["request_id"] for r in rows}) == 2
        assert {(r["operation"], r["brand"]) for r in rows} == {
            (op, brand) for op in ("price", "availability") for brand in ("HYUNDAI", "KIA")
        }
        assert all(r["source"] == kind and r["page"] == r["attempt"] == 1 for r in rows)
    history(tmp_path, channel="stock")


@pytest.mark.parametrize("status", [200, 403])
def test_prior_denial_does_not_count_as_another_network_call(api, tmp_path, status):
    client, calls = api
    path = f"/api/v1/parts/DENY{status}/price?brand=HYUNDAI"
    assert client.get(path, headers={"X-Mobis-Source": "ai"}).status_code == 503
    assert client.get(path, headers={"Host": "erp.example"}).status_code == 503
    rows = history(tmp_path)
    assert len(calls) == 2
    assert [r["phase"] for r in rows] == ["skipped", "request", "warmup"]
    skipped, denied, _ = rows
    assert skipped["source"] == "public" and skipped["http_status"] is None
    assert skipped["reason"] == "prior_denial"
    assert denied["source"] == "ai" and denied["http_status"] == status
    assert denied["result"] == "blocked"
    assert history(tmp_path, request_id=denied["request_id"]) == rows[1:]
    assert history(tmp_path, result="error", proxy_id=denied["proxy_id"], phase="request") == [
        denied
    ]
    if status == 200:
        assert denied["reason"] == "black_y"
    for private in ("synthetic", "private-body", "proxy.invalid", "catalog.invalid"):
        assert private not in json.dumps(rows)


def test_relay_uses_authenticated_source(api, tmp_path):
    client, _ = api
    secret = "e" * 64
    (tmp_path / "relay.sha256").write_text(hashlib.sha256(secret.encode()).hexdigest())
    path = "/api/v1/parts/ITEM123/price?brand=HYUNDAI"
    assert client.get(path, auth=("mobis-relay", "wrong")).status_code == 401
    assert history(tmp_path) == []
    assert client.get(path, auth=("mobis-relay", secret)).status_code == 200
    rows = history(tmp_path)
    assert len(rows) == 2 and all(r["source"] == "relay" for r in rows)
    assert secret not in json.dumps(rows)
