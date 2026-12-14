"""Read the selected 1C document again before processing. Never query customer defaults."""

import sqlite3
from contextlib import closing
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

import httpx
from fastapi import HTTPException
from pydantic import Field

from app.api.nomenclature import connection
from app.ems.parcel import Address, Input, Line, Parcel
from app.integrations.onec import OneCError, customer_endpoint
from app.services.onec_customers import connection_settings


class Row(Input):
    part: str
    kind: str
    kind_name: str
    description: str
    qty: Decimal
    amount: Decimal
    weight_kg: Decimal | None
    hs: str
    origin: str


class Invoice(Input):
    id: UUID
    number: str
    channel: str
    date: str
    carrier: str
    tracking: str
    closed: bool
    returns: bool
    currency: str
    country: str
    weight_kg: Decimal
    length: int
    width: int
    height: int
    recipient: Address
    items: list[Row] = Field(max_length=100)


class Match(Input):
    id: UUID
    number: str
    channel: str
    date: str
    project: str
    country: str


class Results(Input):
    invoices: list[Match] = Field(max_length=21)


def request(db, *, number=None, ident=None):
    (base, username, password), _ = connection_settings(db)
    db.commit()
    if not all([base, username, password]):
        raise HTTPException(503, "Заполните настройки подключения к 1С.")
    try:
        url = customer_endpoint(base).rsplit("/", 1)[0] + "/ems-invoices"
        query = {"id": str(ident)} if ident else {"number": number}
        with httpx.Client(
            auth=(username, password),
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(18, connect=4),
        ) as client:
            response = client.get(url, params=query)
        if response.status_code == 404:
            if ident and b"invoice_not_found" in response.content:
                raise HTTPException(404, "Накладная удалена или недоступна.")
            raise HTTPException(
                503, "Метод /ems-invoices недоступен. Обновите расширение Коравто в 1С."
            )
        if response.status_code in (401, 403):
            raise HTTPException(403, "Проверьте права чтения накладных и справочников в 1С.")
        response.raise_for_status()
        data = response.json(parse_float=Decimal)
        if not ident:
            return Results.model_validate(data)
        invoice = Invoice.model_validate(data)
        if invoice.id != ident:
            raise ValueError
        return invoice
    except (ValueError, httpx.HTTPError, OneCError):
        raise HTTPException(
            502, "Не удалось прочитать накладные из 1С. Проверьте подключение и версию расширения."
        ) from None


def catalog_details(row):
    # A bare number may point to two different manufacturers.
    try:
        with closing(connection()) as db:
            hits = db.execute(
                """SELECT nomenclature_type,english_name,hs_code,net_weight_kg
                FROM articles WHERE part_number=?""",
                (row.part.upper(),),
            ).fetchall()
            keys = {f.upper() for f in (row.kind, row.kind_name) if f}
            if "RNKR" in keys:
                keys.add("RENAULT")
            if "SSYG" in keys:
                keys.add("SSANGYONG")
            matches = [dict(h) for h in hits if not keys or h["nomenclature_type"].upper() in keys]
            return matches[0] if len(matches) == 1 else {}
    except (HTTPException, sqlite3.Error):
        return {}


def units(number, scale):
    return int((Decimal(str(number or 0)) * scale).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def load(db, ident):
    inv = request(db, ident=ident)
    if inv.currency.upper() not in ("840", "USD"):
        raise HTTPException(
            422, "Валюта накладной не USD. Для декларации нужна стоимость товаров в USD."
        )
    if any(line.qty <= 0 or line.qty != int(line.qty) or line.amount < 0 for line in inv.items):
        raise HTTPException(
            422, "В 1С есть строка с дробным или нулевым количеством либо отрицательной суммой."
        )
    lines = []
    for row in inv.items:
        detail = catalog_details(row)
        name = (detail.get("english_name") or row.description).strip()
        weight = row.weight_kg or detail.get("net_weight_kg")
        lines.append(
            Line(
                part=row.part,
                description=name,
                qty=int(row.qty),
                cents=units(row.amount, 100),
                grams=units(weight, 1000),
                hs=str(row.hs or detail.get("hs_code") or ""),
                origin=row.origin.upper(),
            )
        )
    parcel = Parcel(
        service="32" if "premium" in inv.carrier.lower() else "31",
        country=inv.country.upper(),
        recipient=inv.recipient,
        items=lines,
        gross=units(inv.weight_kg, 1000),
        length=inv.length,
        width=inv.width,
        height=inv.height,
    )
    return inv, parcel
