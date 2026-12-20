"""Invoice amounts for FedEx and Korea Post, in USD cents per line."""

import time
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from threading import Lock
from typing import Literal

import httpx
from fastapi import HTTPException
from iso4217 import Currency

from app.ems.parcel import Parcel

Mode = Literal["convert", "already_usd"]
_codes = {str(c.number): c.code for c in Currency}
_codes.update({"810": "RUB", "RUR": "RUB", "РУБ": "RUB", "₽": "RUB", "₩": "KRW"})
_lock = Lock()
_rates: dict[str, tuple[date, Decimal]] = {}
_refresh = 0.0


def code(value: str) -> str:
    key = value.strip().upper().rstrip(".")
    return _codes.get(key.lstrip("0"), key if key in Currency.__members__ else "")


def _download() -> dict[str, tuple[date, Decimal]]:
    # One fixed public table. No order ID, destination, amount or currency is sent.
    response = httpx.get(
        "https://api.frankfurter.dev/v2/rates?base=USD", timeout=4, trust_env=False
    )
    response.raise_for_status()
    rows = response.json(parse_float=Decimal, parse_int=Decimal)
    if not isinstance(rows, list):
        raise ValueError
    rates = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("base") != "USD":
            continue
        key, value = row.get("quote"), row.get("rate")
        if not isinstance(key, str) or not isinstance(value, Decimal) or not value.is_finite():
            continue
        if Decimal("0.000001") <= value <= Decimal("1000000000"):
            try:
                rates[key] = (date.fromisoformat(row["date"]), value)
            except (ValueError, KeyError, TypeError):
                continue
    if not rates:
        raise ValueError
    return rates


def rate(currency: str) -> tuple[date, Decimal] | None:
    global _refresh
    with _lock:
        if time.monotonic() >= _refresh:
            try:
                _rates.update(_download())
                _refresh = time.monotonic() + 3600
            except (httpx.HTTPError, ValueError):
                _refresh = time.monotonic() + 60
        pair = _rates.get(currency)
    today = datetime.now(UTC).date()
    if pair and today - timedelta(days=7) <= pair[0] <= today:
        return pair
    return None


def cents(amounts, per_usd: Decimal = Decimal(1)) -> list[int] | None:
    result = []
    for amount in amounts:
        rounded = int((amount * 100 / per_usd).to_integral_value(rounding=ROUND_HALF_UP))
        if (amount > 0 and not rounded) or rounded > 999999999:
            return None
        result.append(rounded)
    return result


def options(invoice) -> dict | None:
    currency = code(invoice.currency)
    if currency == "USD":
        return None
    amounts = [line.amount for line in invoice.items]
    info = {
        "currency": currency or invoice.currency or "не указана",
        "source": [str(v) for v in amounts],
        "total": str(sum(amounts)),
        "already_usd": cents(amounts),
    }
    pair = rate(currency) if currency else None
    if pair:
        day, per_usd = pair
        info.update(as_of=day.isoformat(), per_usd=str(per_usd), convert=cents(amounts, per_usd))
    return info


def selected(original: Parcel, info: dict | None, mode: Mode | None) -> Parcel:
    if info is None and mode is None:
        return original
    if not info or not mode or not (values := info.get(mode)):
        raise HTTPException(422, "Выберите и проверьте суммы товаров в USD перед выпуском.")
    return original.model_copy(update={"items": [
        row.model_copy(update={"cents": value})
        for row, value in zip(original.items, values, strict=True)
    ]})
