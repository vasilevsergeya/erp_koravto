from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import business_directories as directories
from app.api.auth import current_user
from app.core.db import get_db
from app.services.procurement_progress import summarize

BASE = "/api/directories/"


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(directories.router)
    db = Mock()
    db.execute.return_value = [("Wholesale", 3)]
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[current_user] = lambda: SimpleNamespace(role="manager")
    with TestClient(app) as session:
        yield session


def test_directory_access(client):
    client.app.dependency_overrides[current_user] = lambda: SimpleNamespace(role="staff")
    assert client.get(BASE + "customer-tags").json() == {
        "items": [{"name": "Wholesale", "count": 3}]
    }
    for path in ("order-filters", "procurement-statuses", "currencies"):
        assert client.get(BASE + path).status_code == 403


def test_choices_from_all_orders_without_contacts(client):
    data = dict(
        page=1, page_size=1, total=1000,
        orders=[dict(
            id="00000000-0000-4000-8000-000000000001", number="1", channel="1",
            date="2026-01-01T10:00:00", client="Example", client_code="TEST",
            project="A", amount=10, country="DE", country_name="Germany", status="Новый",
        )],
        filters=dict(
            projects=["B", "", "A", "B"], countries=["Germany"], statuses=["Новый", "Готов"]
        ),
    )
    with patch.object(directories.onec_orders, "fetch", return_value=data) as fetch:
        assert client.get(BASE + "order-filters").json() == {
            "projects": ["A", "B"], "statuses": ["Готов", "Новый"]
        }
        assert fetch.call_args.args[1] == {"page": 1, "page_size": 1}
        del data["filters"]
        assert client.get(BASE + "order-filters").status_code == 503


def test_procurement_statuses_follow_real_allocation_rules(client):
    def status(asked, stage="sent", refused=0, received=0):
        line = dict(qty=2, type_code="PART", blocked="", onec=0)
        entry = dict(asked=asked, stage=stage, refused=refused, promised=received,
                     received=received, supplier_id="supplier")
        return summarize({"part": line}, {"part": [entry]}).status

    rows = client.get(BASE + "procurement-statuses").json()["items"]
    assert {row["name"] for row in rows} == {
        status(0), status(1), status(2, "draft"), status(2),
        status(2, received=1), status(2, refused=1), status(2, received=2),
    }


def test_use_shipment_exchange_rates_and_preserve_missing_quotes(client):
    def rate(code):
        return (date(2026, 1, 15), Decimal("1423.56")) if code == "KRW" else None

    with patch.object(directories.valuation, "rate", side_effect=rate):
        rows = client.get(BASE + "currencies").json()["items"]
    by_code = {row["code"]: row for row in rows}
    assert len(by_code) == len(rows)
    assert by_code["USD"]["per_usd"] == "1"
    assert by_code["KRW"] == {"code": "KRW", "per_usd": "1423.56", "as_of": "2026-01-15"}
    assert by_code["EUR"]["per_usd"] is None
    assert by_code["EUR"]["as_of"] is None
