from datetime import date, timedelta
from decimal import Decimal
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.auth import admin_user
from app.core.db import get_db
from app.integrations.onec import OneCError, customer_endpoint
from app.services.onec_customers import connection_settings

router = APIRouter(prefix="/api/reports", dependencies=[Depends(admin_user)])
Interval = Literal["day", "week", "month"]


class SalesRow(BaseModel):
    date: date
    project_id: str | None
    project: str
    currency_id: str | None
    currency: str
    currency_code: str
    document_count: int = Field(gt=0)
    sales_amount: Decimal = Field(ge=0, decimal_places=2)


class SalesPeriod(BaseModel):
    date_from: date
    date_to: date
    rows: list[SalesRow]


def first_bucket(day: date, interval: Interval) -> date:
    if interval == "month":
        return day.replace(day=1)
    if interval == "week":
        return day - timedelta(days=day.weekday())
    return day


def bucket_index(day: date, start: date, interval: Interval) -> int:
    if interval == "month":
        return (day.year - start.year) * 12 + day.month - start.month
    days = (day - start).days
    return days // 7 if interval == "week" else days


def summarize(period: SalesPeriod, interval: Interval, channel: str | None):
    first = first_bucket(period.date_from, interval)
    channels: dict[str, str] = {}
    series: dict = {}
    for row in period.rows:
        if not period.date_from <= row.date <= period.date_to:
            raise ValueError("1C row outside the requested period")
        project = row.project_id or "unassigned"
        channels[project] = row.project
        if channel is not None and channel != project:
            continue
        key = row.currency_id or "unassigned"
        if key not in series:
            series[key] = {"id": key, "currency": row.currency or row.currency_code,
                           "amount": Decimal(0), "documents": 0, "points": {}}
        line = series[key]
        line["amount"] += row.sales_amount
        line["documents"] += row.document_count
        i = bucket_index(row.date, first, interval)
        point = line["points"].setdefault(i, {"amount": Decimal(0), "documents": 0})
        point["amount"] += row.sales_amount
        point["documents"] += row.document_count
    # Keep exact decimal amounts across the JSON boundary.
    for line in series.values():
        line["amount"] = str(line["amount"])
        for point in line["points"].values():
            point["amount"] = str(point["amount"])
    return {
        "first_bucket": first.isoformat(),
        "bucket_count": bucket_index(period.date_to, first, interval) + 1,
        "channels": [{"id": k, "name": name} for k, name in sorted(
            channels.items(), key=lambda item: (item[1].casefold(), item[0]))],
        "series": sorted(series.values(), key=lambda item: (item["currency"], item["id"])),
    }


@router.get("/sales")
def sales_report(date_from: date, date_to: date, interval: Interval = "day",
                 channel: str | None = None, db: Session = Depends(get_db)):
    if date_from > date_to:
        raise HTTPException(422, "Дата начала позже даты окончания.")
    (base, username, password), _ = connection_settings(db)
    db.commit()  # Release the DB connection before waiting for 1C.
    if not all((base, username, password)):
        raise HTTPException(503, "Подключение к 1С не настроено.")
    try:
        url = customer_endpoint(base).rsplit("/", 1)[0] + "/sales"
        with httpx.Client(auth=(username, password), trust_env=False, follow_redirects=False,
                          timeout=httpx.Timeout(45, connect=5)) as client:
            response = client.get(url, params={"date_from": date_from, "date_to": date_to})
            response.raise_for_status()
        period = SalesPeriod.model_validate(response.json(parse_float=Decimal))
        if (period.date_from, period.date_to) != (date_from, date_to):
            raise ValueError("Unexpected 1C sales period")
        return summarize(period, interval, channel)
    except httpx.TimeoutException:
        raise HTTPException(504, "Истекло время ожидания отчёта из 1С.") from None
    except (OneCError, httpx.HTTPError, ValueError):
        raise HTTPException(502, "Не удалось получить отчёт о продажах из 1С.") from None
