"""PayPal Transaction Search. The only POST is the OAuth token exchange."""

import asyncio
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx

_HOSTS = {"live": "https://api-m.paypal.com", "sandbox": "https://api-m.sandbox.paypal.com"}
_PAGE_SIZE = 500
_MAX_ITEMS = 10_000
_TOO_MANY = "Слишком много операций PayPal. Выберите более короткий период."
_INCOMPLETE = "PayPal вернул неполный или изменившийся отчёт. Повторите загрузку."
# https://developer.paypal.com/reports/reference/t-codes (fees and fee reversals)
_FEE_EVENTS = {f"T{i:04d}" for i in range(100, 119)} | {"T0121", "T1108", "T1109"}


@dataclass(frozen=True, repr=False)
class Report:
    rows: list[dict]
    refreshed_at: datetime | None = None


class PayPalError(RuntimeError):
    """Only fixed messages may cross the API boundary, never provider payloads."""

    def __init__(self, message: str, status_code: int | None = None):
        self.status_code = status_code
        super().__init__(message)


async def _json(response: httpx.Response) -> dict:
    status = response.status_code
    if status == 403:
        raise PayPalError(
            "PayPal отказал в доступе. Включите Transaction Search в настройках "
            "приложения PayPal для выбранного режима и повторите проверку.",
            status,
        )
    if status == 401 or (status == 400 and response.request.method == "POST"):
        raise PayPalError("Проверьте Client ID, Secret и режим подключения PayPal.", status)
    if status == 429:
        raise PayPalError("PayPal ограничил частоту запросов. Повторите позже.", status)
    if status not in (200, 400, 422):
        raise PayPalError("Не удалось получить ответ от PayPal. Повторите позже.", status)

    body = bytearray()
    async for chunk in response.aiter_bytes():
        body.extend(chunk)
        if len(body) > 8 * 1024 * 1024:
            raise PayPalError(_TOO_MANY)
    data = json.loads(body)
    if not isinstance(data, dict):
        raise ValueError
    if status != 200:
        if data.get("name") == "RESULTSET_TOO_LARGE":
            raise PayPalError(_TOO_MANY, status)
        raise PayPalError("PayPal отклонил запрос. Проверьте период отчёта.", status)
    return data


def _time(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    if dt.utcoffset() is None:
        raise ValueError
    return dt.astimezone(UTC)


def _money(amount: dict | None) -> tuple[str, Decimal]:
    if amount is None:
        return "", Decimal(0)
    currency, value = amount["currency_code"], amount["value"]
    # Bound the accepted precision without floating point or silent rounding.
    if not re.fullmatch("[A-Z]{3}", currency) or not re.fullmatch(
        r"-?(?:[0-9]{1,20}(?:\.[0-9]{1,8})?|\.[0-9]{1,8})", value
    ):
        raise ValueError
    return currency, Decimal(value)


def _text(value: str | None) -> str:
    return value.replace("\x00", "").strip() if value is not None else ""


def _movements(detail: dict) -> list[dict]:
    info = detail["transaction_info"]
    event = info["transaction_event_code"]
    txid, status = info["transaction_id"], info["transaction_status"]
    if (
        not re.fullmatch("[A-Za-z0-9_-]{1,24}", txid)
        or not re.fullmatch("T[0-9]{4}", event)
        or not re.fullmatch("[A-Z0-9]", status)
    ):
        raise ValueError
    # Search orders movements by posting time. In particular T1111 has the
    # original hold's initiation date, even if it is released weeks later.
    initiated = _time(info["transaction_initiation_date"])
    updated = (
        _time(info["transaction_updated_date"])
        if info.get("transaction_updated_date")
        else initiated
    )
    payer = detail.get("payer_info") or {}
    name = payer.get("payer_name") or {}
    full_name = _text(name.get("full_name")) or _text(name.get("alternate_full_name"))
    if not full_name:
        parts = (_text(name.get(k)) for k in ("given_name", "middle_name", "surname"))
        full_name = " ".join(filter(None, parts))

    currency, amount = _money(info.get("transaction_amount"))
    fee_currency, charge = _money(info.get("fee_amount"))
    if not currency and not fee_currency:
        raise ValueError
    rows = []
    # Never combine currencies. A fee in a different currency gets its own ledger line.
    for code in dict.fromkeys((currency, fee_currency)):
        if not code or (code != currency and not charge):
            continue
        gross = amount if code == currency else Decimal(0)
        fee = charge if code == fee_currency else Decimal(0)
        # Standalone fees and their refunds can be reported in transaction_amount.
        # Keep the sign PayPal provided, even on a reversal of a fee.
        if event in _FEE_EVENTS and gross and not fee:
            gross, fee = Decimal(0), gross
        net = gross + fee
        if net.copy_abs() >= 10**20:
            raise ValueError
        rows.append(
            {
                "transaction_id": txid,
                "event_code": event,
                "status": status,
                "occurred_at": updated,
                "updated_at": updated,
                "currency": code,
                "gross": gross,
                "fee": fee,
                "net": net,
                "direction": "income" if net > 0 else "expense" if net < 0 else "zero",
                "payer_name": full_name,
                "payer_email": _text(payer.get("email_address")),
                "invoice_id": _text(info.get("invoice_id")),
                # The public invoice number is unrelated to the 1C invoice key.
                "_paypal_invoice": _text((detail.get("cart_info") or {}).get("paypal_invoice_id")),
                "reference_id": _text(info.get("paypal_reference_id")),
                "subject": _text(info.get("transaction_subject")),
            }
        )
    return rows


async def _report(client: httpx.AsyncClient, token: str, start: datetime, end: datetime) -> Report:
    params = {
        "start_date": start.isoformat().replace("+00:00", "Z"),
        "end_date": end.isoformat().replace("+00:00", "Z"),
        "fields": "transaction_info,payer_info,cart_info",
        # A hold and its release can have statuses P and D. PayPal decides which
        # operations affect the balance, so do not narrow this to status S.
        "balance_affecting_records_only": "Y",
        "page_size": str(_PAGE_SIZE),
    }
    rows: dict[tuple, dict] = {}
    received = 0
    refreshed_at = None
    # Use page numbers on the fixed origin. Do not follow links from the response.
    for page in range(1, _MAX_ITEMS // _PAGE_SIZE + 1):
        async with client.stream(
            "GET",
            "/v1/reporting/transactions",
            headers={"Authorization": f"Bearer {token}"},
            params={**params, "page": str(page)},
        ) as response:
            data = await _json(response)
        if data.get("last_refreshed_datetime"):
            refreshed = _time(data["last_refreshed_datetime"])
            if refreshed_at is not None and refreshed_at != refreshed:
                raise PayPalError(_INCOMPLETE)
            refreshed_at = refreshed
        if page == 1:
            total, pages = data["total_items"], data["total_pages"]
            if type(total) is not int or type(pages) is not int or min(total, pages) < 0:
                raise ValueError
            if total > _MAX_ITEMS or pages > _MAX_ITEMS // _PAGE_SIZE:
                raise PayPalError(_TOO_MANY)
            # Some reports index the response at 0, even though requests start at 1.
            first = data.get("page", 1)
            if first not in (0, 1):
                raise ValueError
        details = data.get("transaction_details", [])
        if (
            data["total_pages"] != pages
            or data["total_items"] != total
            or data.get("page", first + page - 1) != first + page - 1
            or not isinstance(details, list)
            or len(details) > _PAGE_SIZE
            or (not details and total)
            or (pages == 0 and total)
        ):
            raise PayPalError(_INCOMPLETE)
        received += len(details)
        for detail in details:
            for row in _movements(detail):
                if not start <= row["occurred_at"] < end:
                    continue
                key = (
                    row["transaction_id"],
                    row["event_code"],
                    row["occurred_at"],
                    row["currency"],
                )
                if key in rows:
                    # A moving page boundary could mean a different entry is missing.
                    raise PayPalError(_INCOMPLETE)
                rows[key] = row
        if page >= pages:
            if received != total:
                raise PayPalError(_INCOMPLETE)
            return Report(list(rows.values()), refreshed_at)
    raise PayPalError(_TOO_MANY)


async def fetch_transactions(
    client_id: str,
    secret: str,
    environment: str,
    start: datetime,
    end: datetime,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Report:
    """Return all balance transactions in [start, end), or fail without partial results."""
    if environment not in _HOSTS or not client_id or not secret:
        raise PayPalError("Заполните настройки подключения PayPal.")
    if start.utcoffset() is None or end.utcoffset() is None:
        raise PayPalError("Укажите часовой пояс отчёта PayPal.")
    start, end = start.astimezone(UTC), end.astimezone(UTC)
    if not timedelta(seconds=1) <= end - start <= timedelta(days=31):
        raise PayPalError("Выберите период отчёта PayPal от 1 секунды до 31 дня.")
    try:
        async with (
            asyncio.timeout(55),
            httpx.AsyncClient(
                base_url=_HOSTS[environment],
                follow_redirects=False,
                trust_env=False,
                timeout=httpx.Timeout(20, connect=5),
                transport=transport,
            ) as client,
        ):
            async with client.stream(
                "POST",
                "/v1/oauth2/token",
                auth=(client_id, secret),
                data={"grant_type": "client_credentials"},
            ) as response:
                token = (await _json(response))["access_token"]
            if not isinstance(token, str) or not re.fullmatch("[!-~]{1,8192}", token):
                raise ValueError
            return await _report(client, token, start, end)
    except (httpx.HTTPError, TimeoutError):
        raise PayPalError("PayPal недоступен. Повторите запрос позже.") from None
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        raise PayPalError("Не удалось проверить данные отчёта PayPal.") from None
