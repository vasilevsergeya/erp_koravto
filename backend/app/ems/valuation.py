"""Invoice amounts for FedEx and Korea Post, in USD cents per line."""

import time
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from threading import Lock
from typing import Literal

import httpx
from fastapi import HTTPException
from iso4217 import Currency

from app.ems.parcel import Parcel, usd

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


def invoice_totals(inv, info: dict | None, parcel: Parcel) -> dict:
    """Sign both original amounts and each available USD comparison with the form."""
    if inv.shipping is None or inv.amount is None:
        return {"error": "1С не передала стоимость доставки или итог накладной. Проверьте заказ в 1С."}
    goods = sum((row.amount for row in inv.items), Decimal(0))
    total = goods + inv.shipping
    result: dict = {
        "source_shipping": str(inv.shipping), "source_total": str(inv.amount),
        "source_goods": str(goods), "currency": inv.currency,
    }
    if inv.shipping < 0 or inv.amount < 0:
        result["error"] = "Стоимость доставки или итог накладной отрицательный. Исправьте заказ в 1С."
        return result
    if total != inv.amount:
        currency = code(inv.currency) or inv.currency
        result["error"] = (
            f"Товары {goods:f} + доставка {inv.shipping:f} = {total:f}. "
            f"Итого в 1С {inv.amount:f}. Расхождение {abs(total - inv.amount):f} {currency}. "
            "Исправьте накладную в 1С и откройте её заново."
        )
        return result

    def compare(goods_cents: int, rate: Decimal) -> dict:
        values = cents([inv.shipping, inv.amount], rate)
        if values is None:
            return {"error": "Доставку или итог 1С нельзя отобразить в USD. Проверьте валюту и суммы."}
        shipping, expected = values
        calculated = goods_cents + shipping
        amounts: dict = {"shipping": shipping, "total": expected}
        if calculated != expected:
            amounts["error"] = (
                f"После округления расхождение составляет {usd(abs(calculated - expected))} USD. "
                "Проверьте валюту и суммы в 1С. Выпуск с доставкой остановлен."
            )
        return amounts

    if info is None:
        result["already_usd"] = compare(parcel.total, Decimal(1))
    else:
        if info.get("already_usd"):
            result["already_usd"] = compare(sum(info["already_usd"]), Decimal(1))
        if info.get("convert"):
            result["convert"] = compare(sum(info["convert"]), Decimal(info["per_usd"]))
    return result


def checked_shipping(source: dict, mode: Mode | None, parcel: Parcel) -> int:
    """Only the checkbox comes from the client. Verify the actual lines before booking."""
    totals = source.get("invoice_totals", {})
    selected = totals.get(mode or "already_usd", {})
    if error := totals.get("error") or selected.get("error"):
        raise HTTPException(422, error)
    shipping = selected.get("shipping")
    if shipping is None or parcel.total + shipping != selected["total"]:
        raise HTTPException(422, "Сумма товаров и доставки не совпадает с итогом 1С. Проверьте заказ.")
    return shipping
