"""Use the internal shipping conversion rate, without requesting a new quote."""

import re
import time
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import httpx

_cached: tuple[float, str] = (0, "")


def rate(value) -> Decimal | None:
    try:
        result = Decimal(str(value))
        if result.is_finite() and Decimal("0.000001") <= result <= Decimal("0.1"):
            return result
    except InvalidOperation:
        pass
    return None


def delivery_rate() -> str:
    global _cached
    now = time.monotonic()
    if _cached[0] > now:
        return _cached[1]
    value = None
    try:
        with httpx.Client(timeout=1.5, trust_env=False) as client:
            response = client.get("http://shop-provider:8080/order-usd-rate")
            response.raise_for_status()
            obj = response.json()
            if isinstance(obj, dict):
                value = rate(obj.get("usd_per_krw"))
    except (httpx.HTTPError, ValueError):
        pass
    _cached = (now + (300 if value else 15), str(value) if value else "")
    return _cached[1]


def converted_charge(charge: dict[str, str], usd_per_krw=None) -> dict[str, str]:
    """Keep the carrier amount intact, adding the other display currency when possible."""
    if charge.keys() not in ({"KRW"}, {"USD"}):
        return charge
    fx = rate(usd_per_krw) or rate(delivery_rate())
    if not fx:
        return charge
    if "USD" in charge:
        won = (Decimal(charge["USD"]) / fx).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        return {**charge, "KRW": str(won)}
    usd = (Decimal(charge["KRW"]) * fx).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return {**charge, "USD": str(usd)}


def amounts(receipt: dict) -> dict:
    won = str(receipt.get("fee", "")).strip()
    if not re.fullmatch(r"[0-9]{1,15}", won):
        return {}
    fees = converted_charge({"KRW": str(int(won))}, receipt.get("usd_per_krw"))
    return {"fee_krw": fees["KRW"], "fee_usd": fees.get("USD", "")}
