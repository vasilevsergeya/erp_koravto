from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.auth import current_user
from app.api.sales_report import SalesPeriod, router, summarize
from app.core.db import get_db


def row(day, channel, currency, amount, count):
    return {"date": day, "project_id": channel, "project": channel or "",
            "currency_id": currency, "currency": currency, "currency_code": "",
            "sales_amount": amount, "document_count": count}


def test_groups_amounts_and_channels_across_year_boundary():
    period = SalesPeriod(date_from=date(2025, 12, 28), date_to=date(2026, 1, 7), rows=[
        row("2025-12-28", "A", "USD", "1.01", 1),
        row("2025-12-29", "A", "USD", "1.20", 2),
        row("2026-01-02", "B", "USD", "2.31", 1),
        row("2026-01-02", None, "EUR", "0.00", 1),
        row("2026-01-02", "A", "USD", "0.10", 1),
    ])
    week = summarize(period, "week", None)
    eur, usd = week["series"]
    assert week["first_bucket"] == "2025-12-22" and week["bucket_count"] == 3
    assert (usd["amount"], usd["documents"]) == ("4.62", 5)
    assert usd["points"] == {0: {"amount": "1.01", "documents": 1},
                             1: {"amount": "3.61", "documents": 4}}
    assert eur["documents"] == 1 and eur["amount"] == "0.00"
    month = summarize(period, "month", "A")
    assert month["first_bucket"] == "2025-12-01" and month["bucket_count"] == 2
    assert month["series"][0]["points"][0]["amount"] == "2.21"
    assert month["series"][0]["points"][1]["documents"] == 1
    assert month["channels"] == week["channels"]
    assert summarize(period, "day", "unassigned")["series"][0]["points"][5]["documents"] == 1
    assert summarize(period, "day", "missing")["series"] == []


def test_sales_endpoint_requires_admin_and_valid_dates():
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: None
    client = TestClient(app)
    url = "/api/reports/sales?date_from=2026-11-30&date_to=2026-11-01"
    with patch("app.api.sales_report.connection_settings") as settings:
        for role in ("staff", "manager"):
            app.dependency_overrides[current_user] = lambda: SimpleNamespace(role=role)
            assert client.get(url).status_code == 403
        app.dependency_overrides[current_user] = lambda: SimpleNamespace(role="admin")
        assert client.get(url).status_code == 422
        settings.assert_not_called()


def test_endpoint_reads_configured_1c_sales_service():
    import httpx

    original = httpx.Client
    period = {"date_from": "2026-11-01", "date_to": "2026-11-30",
              "rows": [row("2026-11-03", "web", "USD", "17.55", 2)]}

    def respond(request):
        assert request.url.path == "/prod/hs/koravto/sales"
        assert dict(request.url.params) == {k: period[k] for k in ("date_from", "date_to")}
        assert request.headers["authorization"].startswith("Basic ")
        return httpx.Response(200, json=period)

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[current_user] = lambda: SimpleNamespace(role="admin")
    app.dependency_overrides[get_db] = lambda: SimpleNamespace(commit=lambda: None)
    client = TestClient(app)
    with (
        patch("app.api.sales_report.connection_settings",
              return_value=(("http://onec.invalid/prod/hs/koravto/customers", "test", "test"), "")),
        patch("app.api.sales_report.httpx.Client",
              side_effect=lambda **kw: original(transport=httpx.MockTransport(respond), **kw))
    ):
        result = client.get("/api/reports/sales?date_from=2026-11-01&date_to=2026-11-30&interval=month")
        assert result.status_code == 200 and result.json()["series"][0]["amount"] == "17.55"
