import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from mobis_api import main
from mobis_api.client import MobisClient


URL = "/internal/assistant/parts/12345-ab678/availability"
EMPTY = '<div class="nodata">검색된 보유점이 없습니다</div>'
LISTED = """
<table><tr><td>Test Store</td><td>Test Road</td><td>010-0000-0000</td></tr></table>
<ul class="indicator"><li><a>2</a></li></ul>
"""


@pytest.fixture
def api(monkeypatch):
    settings = replace(
        main.settings, proxies=("http://a.example:8080", "http://b.example:8080"),
        auth_username="synthetic", auth_password="example", proxy_min_interval_seconds=0,
        proxy_cooldown_seconds=0, max_store_pages=10,
    )
    monkeypatch.setattr(main, "settings", settings)
    monkeypatch.delenv("MOBIS_POOL_DIR", raising=False)
    upstream = AsyncMock()
    monkeypatch.setattr(MobisClient, "_get_once", upstream)
    with TestClient(main.app, base_url="http://mobis:8000") as client:
        client.auth = ("synthetic", "example")
        yield client, upstream


def test_internal_route_requires_auth_and_valid_number(api):
    client, upstream = api
    assert client.get(URL, auth=None).status_code == 401
    assert client.get(URL, headers={"Host": "public.example"}).status_code == 404
    assert client.get(URL.replace("12345-ab678", "bad!")).status_code == 422
    assert client.get("/api/v1/parts/12345AB678/availability").status_code == 404
    upstream.assert_not_awaited()


@pytest.mark.parametrize("pages, expected", [
    ([LISTED], True), ([EMPTY, LISTED], True), ([EMPTY, EMPTY], False),
])
def test_only_first_pages_until_first_match(api, pages, expected):
    client, upstream = api
    upstream.side_effect = pages
    result = client.get(URL)
    assert result.status_code == 200
    assert result.json() == {"part_number": "12345AB678", "available": expected}
    calls = upstream.await_args_list
    assert [c.args[1]["hkgb"] for c in calls] == ["H", "K"][:len(pages)]
    assert all(c.args[1]["pageIndex"] == 1 and c.args[1]["ptno"] == "12345AB678" for c in calls)
    assert len({c.args[-1] for c in calls}) == 1


@pytest.mark.parametrize("flag", ["black", "rateLimited"])
@pytest.mark.parametrize("prefix", [[], [EMPTY]])
def test_refusal_is_terminal_and_never_reported_as_empty(api, flag, prefix):
    client, upstream = api
    upstream.side_effect = prefix + [f'<input id="{flag}" value="Y">' + EMPTY]
    result = client.get(URL)
    assert result.status_code == 503
    assert result.json() == {"detail": "Mobis access restricted"}
    assert upstream.await_count == len(prefix) + 1


def test_deadline_is_unknown_and_releases_proxy(api):
    client, upstream = api
    pool_client = main.app.state.mobis_client
    pool_client.settings = replace(pool_client.settings, request_deadline_seconds=0.03)

    async def delayed(*args):
        await asyncio.sleep(10)

    upstream.side_effect = delayed
    result = client.get(URL)
    assert result.status_code == 503
    assert "deadline exceeded" in result.json()["detail"]
    assert not any(state.busy for state in pool_client.pool.states)


def test_existing_stores_api_still_reads_every_page(api):
    client, upstream = api
    upstream.side_effect = [LISTED, LISTED]
    result = client.get("/api/v1/parts/12345AB678/stores?brand=KIA")
    assert result.status_code == 200
    assert len(result.json()["brands"][0]["stores"]) == 2
    assert [c.args[1]["pageIndex"] for c in upstream.await_args_list] == [1, 2]
