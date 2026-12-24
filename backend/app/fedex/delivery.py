"""FedEx Basic Integrated Visibility, via the private carrier bridge."""

import re
from datetime import datetime

import httpx

from app.services.delivery_types import DeliveryEvent, DeliveryScan, status_changes

# FedEx Developer Portal, Reference Guide, Tracking Event Codes. Prefer the
# specific event over the derived category (e.g. OC/IN, CP/IT or OD/IT).
_STATUS = {
    "OC": "created", "DO": "accepted", "PU": "accepted", "IP": "accepted",
    "HP": "pickup", "OD": "out_for_delivery", "DL": "delivered", "CA": "cancelled",
    "CP": "customs", "CC": "in_transit", "EA": "in_transit",
    **dict.fromkeys(("IT", "AR", "AF", "DP", "TR", "PM", "AC", "OX", "MD", "CH"), "in_transit"),
    **dict.fromkeys(("DE", "DD", "SE", "CD", "PD", "RS", "RT"), "exception"),
}


def _event(row: dict) -> DeliveryEvent | None:
    code = row.get("code") or ""
    derived = row.get("derived") or ""
    if not isinstance(code, str) or not isinstance(derived, str):
        raise ValueError("Invalid tracking status")
    scans = row.get("scans", [])
    if not isinstance(scans, list):
        raise ValueError("Invalid tracking scans")
    dates: dict[str, datetime] = {}
    timed: list[tuple[datetime, str]] = []
    returning = False
    malformed = False
    for item in scans:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            malformed = True
            continue
        kind, raw = item
        if not isinstance(kind, str) or not kind:
            continue
        if kind == "RS":
            returning = True
        try:
            stamp = datetime.fromisoformat(raw)
        except (ValueError, TypeError):
            continue
        if not stamp.tzinfo:
            continue
        if kind not in dates or stamp > dates[kind]:
            dates[kind] = stamp
        if kind in _STATUS:
            timed.append((stamp, kind))
    if not code and not derived:
        if not dates:
            if malformed:
                raise ValueError("No valid tracking scans")
            return None
        code = max(dates, key=dates.__getitem__)
    status = _STATUS.get(code) or _STATUS.get(derived) or "unknown"
    # RS means returning, not returned. Keep polling until a delivery scan.
    if status == "delivered" and returning:
        status = "returned"
    # The bridge can supply newest first and scans can have different offsets.
    timed.sort(key=lambda pair: pair[0])
    history = status_changes(
        DeliveryScan("returned" if kind == "DL" and returning else _STATUS[kind], stamp)
        for stamp, kind in timed
    )
    return DeliveryEvent(status, dates.get(code or derived), history)


def fetch_fedex(tracking: list[str]) -> dict[str, DeliveryEvent | None]:
    """Absent result = retry, explicit null = no carrier information yet."""
    numbers = list(dict.fromkeys(tracking))
    if not numbers:
        return {}
    if len(numbers) > 30 or any(not re.fullmatch(r"[0-9]{12}", n) for n in numbers):
        raise ValueError("Invalid FedEx tracking batch")
    response = httpx.post(
        "http://shop-provider:8080/fedex-track", json={"tracking": numbers},
        timeout=httpx.Timeout(35, connect=3), trust_env=False, follow_redirects=False,
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("Invalid FedEx tracking response")
    result: dict[str, DeliveryEvent | None] = {}
    for number in numbers:
        if number not in payload:
            continue
        row = payload[number]
        if row is None:
            result[number] = None
        elif isinstance(row, dict):
            try:
                result[number] = _event(row)
            except (TypeError, ValueError):
                continue
    return result
