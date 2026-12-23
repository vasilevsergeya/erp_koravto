"""Public directory and row matching without a network connection or real orders."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.auth import current_user
from app.api.onec_orders import attach_hs_rejections
from app.ems import api, hs_codes


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(api.router)
    hs_codes._load.cache_clear()
    with TestClient(app) as c:
        yield c
    hs_codes._load.cache_clear()


def reply(html):
    return httpx.Response(200, text=html, request=httpx.Request("POST", hs_codes.URL))


def test_directory_access_grouping_and_cache(client):
    url = "/api/ems/hs-codes/"
    with patch.object(hs_codes.httpx, "stream") as stream:
        assert client.get(url + "0123").status_code == 401
        client.app.dependency_overrides[current_user] = lambda: SimpleNamespace(role="manager")
        for value in ("123", "00123", "AB12", "０１２３"):
            assert client.get(url + value).status_code == 422
        stream.assert_not_called()
        stream.return_value.__enter__.return_value = reply("""
            <td hscdno="0123411111" econtents="not a result"></td>
            <tbody id="srchResult">
            <tr><td hscdno="0123456789" econtents="Seal &amp; cap"></td>
            <td hscdno="0123456789" econtents="Seal &amp; cap"></td></tr>
            <tr><td hscdno="0123456789" econtents="Other"></td></tr>
            <tr><td hscdno="1234000000" econtents="wrong heading"></td></tr>
            <tr><td hscdno="0123oops" econtents="invalid"></td></tr>
            </tbody>
        """)
        for _ in range(2):
            assert client.get(url+"0123").json() == [
                {"code": "0123456789", "names": ["Seal & cap", "Other"]}
            ]
        stream.assert_called_once()
        assert stream.call_args.args == ("POST", hs_codes.URL)
        assert stream.call_args.kwargs["data"] == {
            "keyword": "0123", "searchDiv": "kindSearch", "gubun": "03", "mobileYn": "N",
        }


def test_directory_error_does_not_poison_cache(client):
    client.app.dependency_overrides[current_user] = lambda: SimpleNamespace(role="admin")
    url = "/api/ems/hs-codes/0001"
    with patch.object(hs_codes.httpx, "stream") as stream:
        stream.return_value.__enter__.side_effect = [
            httpx.ReadTimeout("private"), reply("<html>wrong response</html>"),
            reply('<tbody id="srchResult"><tr><td>검색값이 없습니다.</td></tr></tbody>'),
        ]
        for _ in range(2):
            r = client.get(url)
            assert r.status_code == 503 and "private" not in r.text
        assert client.get(url).json() == []


def test_rejections_follow_submitted_lines_until_success():
    code = "012345"
    saved = {"itemized": True, "parcel": {"country": "DE", "items": [
        {"part": "A", "hs": code}, {"part": "B", "hs": "0123456789"},
        {"part": "A", "hs": code}, {"part": "OLD", "hs": code},
    ]}}
    assert hs_codes.rejected_lines({"itemized": False}, code) == []
    assert hs_codes.rejected_lines(saved | {"source_indices": [2, 1, None, 4]}, code) == [
        {"index": 2, "part": "A"}, {"index": 4, "part": "OLD"},
    ]
    record = SimpleNamespace(id="r", state="rejected", snapshot="saved",
                             error="ERR-223. Проверьте HS-код 012345 в таблице товаров EMS.")
    ready = SimpleNamespace(state="ready")
    order = SimpleNamespace(id="x", country="DE", items=[
        SimpleNamespace(part=p, hs="") for p in ("A","B","A","NEW")
    ])
    db = Mock()
    db.execute.return_value = [(record,), (ready,)]
    with patch("app.api.onec_orders.decrypt", return_value=saved):
        attach_hs_rejections(db, order)
        assert [i.ems_rejected_hs for i in order.items] == [code, "", code, ""]
        order.country = "AU"
        attach_hs_rejections(db, order)
        assert not any(i.ems_rejected_hs for i in order.items)
        order.country = "DE"
        db.execute.return_value = [(ready,), (record,)]
        attach_hs_rejections(db, order)
        assert not any(i.ems_rejected_hs for i in order.items)
