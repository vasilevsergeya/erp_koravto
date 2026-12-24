"""Read the selected 1C document again before processing. Never query customer defaults."""

import re
import sqlite3
from contextlib import closing
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
from fastapi import HTTPException
from pydantic import Field

from app.api.nomenclature import connection
from app.ems import valuation
from app.ems.customs import Customs
from app.ems.parcel import (
    CONTENTS_PATTERN,
    HS_PATTERN,
    Address,
    Input,
    Line,
    Parcel,
    shipping_description,
)
from app.integrations.onec import OneCError, customer_endpoint
from app.models import now
from app.services.onec_customers import connection_settings


def issue_date() -> date:
    return now().astimezone(ZoneInfo("Asia/Seoul")).date()


def invoice_number(number: str, day: date) -> str:
    # Keep significant digits including any numeric prefix. Never use a tracking
    # number or a sales-channel order number in place of the 1C document.
    digits = re.sub(r"[^0-9]", "", number).lstrip("0")
    if not digits or len(digits) > 26:
        raise ValueError("Проверьте номер расходной накладной в 1С.")
    return f"KRV{day:%y%m%d}{digits.zfill(8)}"


class Row(Input):
    part: str
    kind: str
    kind_name: str
    description: str
    qty: Decimal
    amount: Decimal
    weight_kg: Decimal | None = None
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
    currency: str = ""
    amount: Decimal | None = None
    shipping: Decimal | None = None
    country: str
    weight_kg: Decimal | None = None
    fedex_package_type: str = ""
    fedex_street_lines: list[str] = Field(default_factory=list, max_length=3)
    length: int = 0
    width: int = 0
    height: int = 0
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
        # /orders returns the same lines plus СтоимостьДоставки and СуммаДокумента
        # in one read. Keep the lightweight EMS search for document numbers.
        endpoint = "/orders" if ident else "/ems-invoices"
        url = customer_endpoint(base).rsplit("/", 1)[0] + endpoint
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
                503, f"Метод {endpoint} недоступен. Обновите расширение Коравто в 1С."
            )
        if response.status_code in (401, 403):
            raise HTTPException(403, "Проверьте права чтения накладных и справочников в 1С.")
        response.raise_for_status()
        data = response.json(parse_float=Decimal)
        if not ident:
            return Results.model_validate(data)
        invoice = Invoice.model_validate(data, extra="ignore")
        invoice.date = invoice.date.partition("T")[0]
        if invoice.id != ident:
            raise ValueError
        return invoice
    except (ValueError, httpx.HTTPError, OneCError):
        raise HTTPException(
            502, "Не удалось прочитать накладные из 1С. Проверьте подключение и версию расширения."
        ) from None


def units(number, scale):
    return int((Decimal(str(number or 0)) * scale).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def catalog_rows(rows):
    parts = sorted({row.part.upper() for row in rows if row.part})
    by_number = {}
    if not parts:
        return by_number
    try:
        # One read-only lookup per invoice, never a lookup for each line.
        with closing(connection()) as catalog:
            marks = ",".join("?" for _ in parts)
            for hit in catalog.execute(
                f"SELECT part_number, nomenclature_type, english_name, hs_code "
                f"FROM articles WHERE part_number IN ({marks})", parts
            ):
                by_number.setdefault(hit["part_number"], []).append(dict(hit))
    except (HTTPException, sqlite3.Error):
        # Don't use a partial result or substitute 1C codes if the catalogue is offline.
        return {}
    return by_number


def catalog_match(row, by_number):
    aliases = {"MOBIS": "MOBS", "RNKR": "RENAULT", "SSANGYONG": "SSYG"}
    keys = {x.upper() for x in (row.kind, row.kind_name) if x}
    keys.update(aliases[k] for k in keys.copy() if k in aliases)
    matches = [
        hit for hit in by_number.get(row.part.upper(), ())
        if not keys or (hit["nomenclature_type"] or "").upper() in keys
    ]
    return matches[0] if len(matches) == 1 else {}


def invoice_line(row, catalog, *, amount_in_usd=True):
    hit = catalog_match(row, catalog)
    code = str(hit.get("hs_code") or "").strip()
    raw = row.description
    name = shipping_description(raw)
    if not re.fullmatch(CONTENTS_PATTERN, name) or len(name) > 70:
        raw = (hit.get("english_name") or raw).strip()
        name = shipping_description(raw)
    weight = row.weight_kg or Decimal(0)
    return Line(
        part=row.part, description=name if len(name) <= 70 else raw, qty=int(row.qty),
        cents=units(row.amount, 100) if amount_in_usd else 0,
        grams=units(weight * row.qty, 1000) if weight > 0 else 0,
        hs=code if re.fullmatch(HS_PATTERN, code) else "",
        origin=row.origin.upper(),
    )


def carrier_mismatch(carrier: str, *, fedex: bool = False) -> bool:
    """The invoice carrier is advisory. EMS and Premium share Korea Post."""
    name = carrier.strip()
    pattern = r"fed\s*ex" if fedex else r"ems|korea\s*post"
    return bool(name) and not re.search(pattern, name, re.I)


def load(db, ident):
    inv = request(db, ident=ident)
    if any(line.qty <= 0 or line.qty != int(line.qty) or line.amount < 0 for line in inv.items):
        raise HTTPException(
            422, "В 1С есть строка с дробным или нулевым количеством либо отрицательной суммой."
        )
    catalog = catalog_rows(inv.items)
    # Non-USD goods are priced only after the manager confirms the denomination.
    amount_in_usd = valuation.code(inv.currency) == "USD"
    lines = [invoice_line(row, catalog, amount_in_usd=amount_in_usd) for row in inv.items]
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


def check_lines(p: Parcel, original: Parcel, customs: Customs | None = None) -> bool:
    if p.gross != original.gross:
        raise HTTPException(409, "Полный вес должен совпадать с накладной 1С.")
    if customs is not None:
        return customs.check(p, original)
    # Older clients do not explicitly submit a declaration. Keep the 1C lock.
    if [(i.part, i.qty, i.cents) for i in p.items] != [
        (i.part, i.qty, i.cents) for i in original.items
    ]:
        raise HTTPException(409, "Артикулы, количества и суммы должны совпадать с 1С.")
    # Net grams, descriptions and HS codes may be corrected for this issue.
    # The carrier validators still require positive grams on every line.
    for pos, (row, expected) in enumerate(zip(p.items, original.items), 1):
        if expected.origin and row.origin != expected.origin:
            raise HTTPException(409, f"Строка {pos}. Страна производства расходится с 1С.")
    return False
