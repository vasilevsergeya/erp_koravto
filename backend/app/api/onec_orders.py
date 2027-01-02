"""Expense invoices with confirmed shipping labels linked by the 1C invoice UUID."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated, Literal
from urllib.parse import quote, urlencode
from uuid import UUID

import httpx
from cryptography.exceptions import InvalidTag
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, ValidationError, computed_field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.auth import current_user
from app.core.db import get_db
from app.core.security import decrypt
from app.ems.customs import unit_usd
from app.ems.hs_codes import rejected_hs, rejected_lines
from app.ems.money import amounts, converted_charge
from app.ems.parcel import Line
from app.ems.tracking import confirmed_track
from app.fedex.model import FedexDocument
from app.fedex.packaging import (
    PACKAGING_TYPES,
    FedexPackaging,
    packaging_code,
    selected_packaging,
    standard_packaging,
)
from app.fedex.shipment import SERVICES as FEDEX_SERVICES
from app.integrations.onec import OneCError, customer_endpoint
from app.models import EmsDocument
from app.services.delivery import DeliveryLookup
from app.services.onec_customers import connection_settings
from app.services.order_dialogs import order_dialogs, register_dialogs
from app.services.procurement_progress import Progress, SupplyItem, attach_progress


def order_reader(user=Depends(current_user)):
    if user.role not in ("admin", "manager"):
        raise HTTPException(403, "Заказы доступны менеджерам и администраторам.")


router = APIRouter(prefix="/api/onec-orders", dependencies=[Depends(order_reader)])
DB = Annotated[Session, Depends(get_db)]


class Dialog(BaseModel):
    id: str
    channel: Literal["email", "whatsapp"]
    label: str


class Summary(BaseModel):
    id: UUID
    number: str
    channel: str
    date: datetime
    client: str
    client_code: str
    project: str
    amount: Decimal
    currency: str = ""
    currency_name: str = ""
    country: str
    country_name: str
    status: str
    supply_items: list[SupplyItem] | None = Field(default=None, exclude=True)
    procurement: Progress | None = None
    tracking: str = ""
    delivery: dict | None = None
    latest_tracking: str = ""
    latest_delivery: dict | None = None
    latest_fees: dict[str, str] = Field(default_factory=dict)
    fedex_delivery: dict | None = None
    ems_delivery: dict | None = None
    fedex_tracking: str = ""
    fedex_sync: str = ""
    ems_tracking: str = ""
    ems_sync: str = ""
    fee_krw: str = ""
    fee_usd: str = ""
    linked_dialogs: list[Dialog] = Field(default_factory=list)
    client_emails: list[str] = Field(default_factory=list, exclude=True)
    client_phones: list[str] = Field(default_factory=list, exclude=True)
    recipient_email: str = Field(default="", exclude=True)
    recipient_phone: str = Field(default="", exclude=True)


class Choices(BaseModel):
    projects: list[str]
    countries: list[str]
    statuses: list[str]


SortKey = Literal[
    "order", "number", "date", "client", "client_code", "amount", "project", "country", "status"
]
FilterValue = Annotated[str | None, Query(max_length=250)]


class Page(BaseModel):
    page: int
    page_size: int
    total: int = Field(ge=0)
    orders: list[Summary] = Field(max_length=100)
    filters: Choices | None = None


class Recipient(BaseModel):
    name: str
    street: str
    city: str
    region: str
    postal: str
    email: str
    phone: str


class Item(BaseModel):
    part: str
    kind: str
    kind_name: str
    description: str
    qty: Decimal
    received_qty: Decimal | None = None
    price: Decimal
    amount: Decimal
    weight_kg: Decimal | None
    hs: str
    ems_rejected_hs: str = ""
    origin: str


class ExtraReceipt(BaseModel):
    part: str
    kind: str
    description: str
    received_qty: Decimal


class DeclaredItem(BaseModel):
    part: str
    description: str
    qty: int
    unit_usd: Decimal
    rounding_cents: int | None = Field(default=None, exclude_if=lambda value: value is None)
    cents: int
    grams: int
    hs: str
    origin: str
    sku: str = ""


class Declaration(BaseModel):
    total_cents: int
    items: list[DeclaredItem]


class ShippingReceipt(BaseModel):
    id: str
    carrier: Literal["ems", "fedex"]
    created: datetime
    tracking: str
    delivery: dict | None = None
    archived: Literal["", "cancelled", "replaced"] = ""
    has_invoice: bool
    has_postage_free_label: bool = False
    fees: dict[str, str] = Field(default_factory=dict)
    package_summary: str = ""
    customs: Declaration | None = None


class Detail(Summary):
    shipping_receipts: list[ShippingReceipt] = Field(default_factory=list)
    receipt_status: Literal["ok", "forbidden", "unavailable", "legacy"] = "legacy"
    extra_received: list[ExtraReceipt] = Field(default_factory=list)
    posted: bool
    closed: bool
    returns: bool
    carrier: str
    tracking: str = Field(...)
    weight_kg: Decimal | None
    fedex_package_type: str = ""
    length: Decimal = Decimal(0)
    width: Decimal = Decimal(0)
    height: Decimal = Decimal(0)
    company: str
    recipient: Recipient
    items: list[Item]
    payment: str
    shipping: Decimal
    discount: Decimal
    extra: Decimal
    supplement_status: str = ""
    supplement_amount: Decimal = Decimal(0)
    refunded: Decimal
    comment: str
    client_comment: str

    @computed_field
    @property
    def fedex_packaging(self) -> FedexPackaging | None:
        return standard_packaging(self.fedex_package_type)

    @computed_field
    def packaging_type(self) -> str:
        return packaging_code(self.fedex_package_type)

    @computed_field
    def packaging_types(self) -> list[FedexPackaging]:
        return list(PACKAGING_TYPES)


def receipt_data(snapshot: str, document_id: str) -> dict:
    try:
        data = decrypt(snapshot, document_id)
        return data if isinstance(data, dict) else {}
    except (InvalidTag, ValueError):
        # A missing snapshot must not hide a valid label or its PDF.
        return {}


def fedex_charge(snapshot: str, document_id: str) -> dict[str, str]:
    return receipt_data(snapshot, document_id).get("carrier_charge", {})


def package_summary(data: dict) -> str:
    """Show the confirmed measurements even while a tracking update is pending."""
    package = data.get("onec_package")
    if not isinstance(package, dict):
        return ""
    name = next((p.name for p in PACKAGING_TYPES if p.code == package.get("fedex_package_type")), "")
    gross = data.get("parcel", {}).get("gross")
    if not name or type(gross) is not int or gross <= 0:
        return ""
    parts = [name, f"{gross} г"]
    sides = [package.get(key) for key in ("length", "width", "height")]
    if all(type(side) is int and side > 0 for side in sides):
        parts.append(" × ".join(map(str, sides)) + " см")
    return " · ".join(parts)


def declaration(data: dict, *, ems: bool = False) -> Declaration | None:
    """Expose only the issued goods. Never use today's order or its recipient."""
    if ems and not data.get("itemized"):
        # Early Korea Post bookings declared one consolidated line.
        return None
    try:
        rows = [Line.model_validate(row) for row in data["parcel"]["items"]]
        total = sum(row.cents for row in rows)
        if not rows or data.get("customs_cents", total) != total:
            return None
        prices = data.get("unit_usd")
        rounding = data.get("rounding_cents")
        identifiers = data.get("product_ids")
        items = []
        for i, row in enumerate(rows):
            price = prices[i] if prices is not None else unit_usd(row.cents, row.qty)
            sku = identifiers[i]["mpid"] if isinstance(identifiers, list) else ""
            items.append(DeclaredItem(
                part=row.part, description=row.description, qty=row.qty, unit_usd=price,
                rounding_cents=rounding[i] if rounding is not None else None,
                cents=row.cents, grams=row.grams, hs=row.hs, origin=row.origin, sku=sku,
            ))
        return Declaration(total_cents=total, items=items)
    except (ValueError, KeyError, TypeError, IndexError):
        return None


def attach_ems_tracking(db: Session, rows: list[Summary]) -> None:
    # The receipt is saved against the exact invoice before PDF storage. Keep
    # that link authoritative even if the storage service is unavailable.
    by_id = {str(row.id): row for row in rows}
    if not by_id:
        return
    details = {key: row for key, row in by_id.items() if isinstance(row, Detail)}
    for detail_row in details.values():
        detail_row.shipping_receipts = []
    for row in rows:
        row.latest_tracking = ""
        row.latest_fees = {}
        row.fedex_tracking = row.fedex_sync = ""
        row.ems_tracking = ""
        row.ems_sync = ""
        row.fee_krw = row.fee_usd = ""
    issued: dict[tuple[str, str], str] = {}
    latest: dict[str, tuple[datetime, str]] = {}

    def register(invoice_id: str, track: str, document_id: str, created_at: datetime) -> None:
        # Compare label times across carriers, independently of 1C sync and scan times.
        issued[invoice_id, track] = document_id
        key = (created_at, document_id)
        if invoice_id not in latest or key > latest[invoice_id]:
            latest[invoice_id] = key
            by_id[invoice_id].latest_tracking = track

    # Only the open order needs historical labels and invoice availability.
    # Defer the register's FedEx snapshots until we know which labels are current.
    fedex = select(
        FedexDocument.invoice_id, FedexDocument.tracking, FedexDocument.onec_sync,
        FedexDocument.id, FedexDocument.created_at, FedexDocument.state,
    )
    if details:
        fedex = fedex.add_columns(FedexDocument.has_invoice, FedexDocument.snapshot)
    fedex = fedex.where(
        FedexDocument.invoice_id.in_(by_id.keys()),
        FedexDocument.state.in_(("saving", "ready", "cancelled") if details else ("saving", "ready")),
    ).order_by(FedexDocument.created_at.desc(), FedexDocument.id.desc())
    for doc in db.execute(fedex):
        invoice_id, track, status = doc.invoice_id, doc.tracking, doc.onec_sync
        row = by_id[invoice_id]
        if len(track) != 12 or not track.isascii() or not track.isdigit():
            continue
        if invoice_id in details:
            saved = receipt_data(doc.snapshot, doc.id)
            details[invoice_id].shipping_receipts.append(ShippingReceipt(
                id=doc.id, carrier="fedex", created=doc.created_at, tracking=track,
                archived="cancelled" if doc.state == "cancelled" else "",
                has_invoice=doc.has_invoice, fees=saved.get("carrier_charge", {}),
                package_summary=package_summary(saved), customs=declaration(saved),
            ))
        if row.fedex_tracking or doc.state == "cancelled":
            continue
        register(invoice_id, track, doc.id, doc.created_at)
        row.fedex_tracking = track
        row.fedex_sync = status
        if row.tracking.strip() != track and status == "synced":
            row.fedex_sync = "conflict"
        if not row.tracking.strip():
            row.tracking = track
    stmt = select(
        EmsDocument.invoice_id, EmsDocument.receipt, EmsDocument.id, EmsDocument.created_at,
    ).where(
        EmsDocument.invoice_id.in_(by_id.keys()),
        EmsDocument.mode == "production",
        EmsDocument.state.in_(("saving", "ready")),
    ).order_by(EmsDocument.created_at.desc(), EmsDocument.id.desc())
    if details:
        stmt = stmt.add_columns(EmsDocument.snapshot)
    for invoice_id, receipt, document_id, created_at, *snapshot_values in db.execute(stmt):
        track = confirmed_track(receipt)
        if not track:
            continue
        order = by_id[invoice_id]
        replaced = receipt.get("replaced_by")
        if invoice_id not in details and (replaced or order.ems_tracking):
            continue
        fees = amounts(receipt)
        prices = {currency: fees[key] for currency, key in (("USD", "fee_usd"), ("KRW", "fee_krw"))
                  if fees.get(key)}
        if invoice_id in details:
            saved = receipt_data(snapshot_values[0], document_id)
            details[invoice_id].shipping_receipts.append(ShippingReceipt(
                id=document_id, carrier="ems", created=created_at, tracking=track,
                archived="replaced" if replaced else "", has_invoice=True,
                has_postage_free_label=receipt.get("has_postage_free_label") is True,
                fees=prices, package_summary=package_summary(saved), customs=declaration(saved, ems=True),
            ))
        if replaced or order.ems_tracking:
            continue
        register(invoice_id, track, document_id, created_at)
        if latest[invoice_id][1] == document_id:
            order.latest_fees = prices
        order.ems_tracking = track
        order.ems_sync = receipt.get("onec_sync", "")
        order.fee_krw = fees.get("fee_krw", "")
        order.fee_usd = fees.get("fee_usd", "")
        if not order.tracking.strip():
            order.tracking = track
        elif order.tracking.strip() != track and not (
            (receipt.get("previous_id") or receipt.get("mismatch_confirmed"))
            and order.ems_sync == "pending"
        ):
            order.ems_sync = "conflict"

    # One query for the selected FedEx labels on the page, without PDFs or past shipments.
    pending = {
        document_id: by_id[ident] for ident, (_, document_id) in latest.items()
        if ident not in details and by_id[ident].latest_tracking == by_id[ident].fedex_tracking
    }
    if pending:
        stmt = select(FedexDocument.id, FedexDocument.snapshot).where(FedexDocument.id.in_(pending.keys()))
        for document_id, snapshot in db.execute(stmt):
            pending[document_id].latest_fees = converted_charge(fedex_charge(snapshot, document_id))

    numbers = [number for r in rows for number in (r.tracking, r.fedex_tracking, r.ems_tracking)]
    for detail_row in details.values():
        numbers.extend(label.tracking for label in detail_row.shipping_receipts)
    lookup = DeliveryLookup(db, numbers)

    def status_for(ident, track):
        return lookup.get(ident, track, issued=issued.get((ident, track)))

    for order in rows:
        invoice_id = str(order.id)
        order.fedex_delivery = status_for(invoice_id, order.fedex_tracking)
        order.ems_delivery = status_for(invoice_id, order.ems_tracking)
        order.delivery = status_for(invoice_id, order.tracking)
        order.latest_delivery = status_for(invoice_id, order.latest_tracking)
        if isinstance(order, Detail):
            current_id = latest[invoice_id][1] if invoice_id in latest else None
            order.shipping_receipts.sort(
                key=lambda label: (label.id == current_id, label.created, label.id), reverse=True,
            )
            for label in order.shipping_receipts:
                if label.id == current_id and label.carrier == "fedex":
                    label.fees = converted_charge(label.fees)
                    order.latest_fees = label.fees
                label.delivery = lookup.get(invoice_id, label.tracking, issued=label.id)


def attach_hs_rejections(db: Session, order: Detail) -> None:
    # Only the detail page needs line hints. Stop at a successful registration,
    # so a later rejected reissue can be flagged without reviving older errors.
    for item in order.items:
        item.ems_rejected_hs = ""
    stmt = select(EmsDocument).where(
        EmsDocument.invoice_id == str(order.id), EmsDocument.mode == "production",
        EmsDocument.state.in_(("rejected", "saving", "ready")),
    ).order_by(EmsDocument.created_at.desc(), EmsDocument.id.desc())
    for (record,) in db.execute(stmt):
        if record.state in ("saving", "ready"):
            break
        code = rejected_hs(record)
        if not code:
            continue
        try:
            saved = decrypt(record.snapshot, record.id)
        except (InvalidTag, ValueError):
            continue
        if saved["parcel"]["country"] != order.country.strip().upper():
            continue
        for line in rejected_lines(saved, code):
            if line["index"] < len(order.items):
                item = order.items[line["index"]]
                if item.part.strip() == line["part"] and not item.ems_rejected_hs:
                    item.ems_rejected_hs = code


def order_connection(db):
    (base, username, password), _ = connection_settings(db)
    db.commit()  # Release the session's connection before the call to 1C.
    if not all((base, username, password)):
        raise HTTPException(503, "Подключение к 1С не настроено.")
    return base, username, password


def fetch(db, params):
    return fetch_connected(order_connection(db), params)


def fetch_connected(connection, params):
    base, username, password = connection
    try:
        url = customer_endpoint(base).rsplit("/", 1)[0] + "/orders"
        with httpx.Client(
            auth=(username, password),
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(30, connect=5),
        ) as client:
            # The 1C HTTP service reads "+" literally, including between first and last names.
            response = client.get(url + "?" + urlencode(params, quote_via=quote))
        if response.status_code in (401, 403):
            raise HTTPException(403, "Проверьте права чтения накладных и справочников в 1С.")
        if response.status_code == 404:
            if "id" in params and b"invoice_not_found" in response.content:
                raise HTTPException(404, "Накладная удалена или недоступна.")
            raise HTTPException(
                503,
                "В 1С недоступен список заказов. Обновите расширение «Коравто» и нажмите «Обновить».",
            )
        response.raise_for_status()
        return response.json(parse_float=Decimal)
    except httpx.TimeoutException:
        raise HTTPException(504, "1С не ответила вовремя. Повторите запрос.") from None
    except (OneCError, httpx.HTTPError, ValueError):
        raise HTTPException(502, "Не удалось получить заказы из 1С.") from None


def parse_page(data, params):
    try:
        result = Page.model_validate(data)
    except ValidationError:
        raise HTTPException(502, "Проверьте формат списка заказов в расширении 1С.") from None
    if result.filters is None and params.keys() - {"q", "page", "page_size"}:
        # A previous extension silently ignores unknown parameters.
        raise HTTPException(503, "Для фильтров и сортировки обновите расширение «Коравто» в 1С.")
    if "status" in params and any(row.status != params["status"] for row in result.orders):
        raise HTTPException(502, "Данные 1С не соответствуют выбранным фильтрам.")
    if (
        (result.page, result.page_size) != (params["page"], params["page_size"])
        or len(result.orders) > min(result.page_size, result.total)
        or len({row.id for row in result.orders}) != len(result.orders)
    ):
        raise HTTPException(502, "Получена некорректная страница заказов из 1С.")
    return result


@router.get("")
def orders(
    db: DB,
    page: int = Query(1, ge=1, le=1_000_000),
    page_size: int = Query(25, ge=1, le=100),
    q: str = Query("", max_length=100),
    date_from: date | None = None,
    date_to: date | None = None,
    project: FilterValue = None,
    country: FilterValue = None,
    status: FilterValue = None,
    procurement: bool = False,
    sort: SortKey = "date",
    direction: Literal["asc", "desc"] = "desc",
) -> Page:
    if date_from and date_to and date_from > date_to:
        raise HTTPException(422, "Дата начала позже даты окончания.")
    params: dict[str, int | str] = {"page": page, "page_size": page_size}
    if q.strip():
        params["q"] = q.strip()
    if date_from:
        params["date_from"] = date_from.isoformat()
    if date_to:
        params["date_to"] = date_to.isoformat()
    # Omitted values mean all. Explicit empty strings select unassigned fields.
    for key, value in (("project", project), ("country", country), ("status", status)):
        if value is not None:
            params[key] = value
    if (sort, direction) != ("date", "desc"):
        params.update(sort=sort, direction=direction)
    if procurement:
        params["procurement"] = 1
    result = parse_page(fetch(db, {**params, "contacts": 1}), params)
    if any(
        (date_from and row.date.date() < date_from)
        or (date_to and row.date.date() > date_to)
        or (project is not None and row.project != project)
        or (country is not None and (row.country_name or row.country) != country)
        for row in result.orders
    ):
        raise HTTPException(502, "Данные 1С не соответствуют выбранным фильтрам.")
    if procurement:
        attach_progress(db, result.orders)
    attach_ems_tracking(db, result.orders)
    links = register_dialogs(db, result.orders)
    for row in result.orders:
        row.linked_dialogs = [Dialog(**item) for item in links.get(row.id, ())]
    return result


@router.get("/{order_id}")
def detail(order_id: UUID, db: DB) -> Detail:
    try:
        order = Detail.model_validate(fetch(db, {"id": str(order_id)}))
    except ValidationError:
        raise HTTPException(502, "Проверьте формат карточки заказа в расширении 1С.") from None
    if order.id != order_id:
        raise HTTPException(502, "1С вернула другую накладную. Обновите список заказов.")
    attach_ems_tracking(db, [order])
    attach_hs_rejections(db, order)
    order.linked_dialogs = [Dialog(**row) for row in order_dialogs(db, order)]
    if order.receipt_status == "ok" and any(i.received_qty is None for i in order.items):
        order.receipt_status = "unavailable"
    if order.receipt_status != "ok":
        order.extra_received = []
        for item in order.items:
            item.received_qty = None
    if order.receipt_status == "ok":
        attach_progress(db, [order])
    return order


class DeliveryOption(BaseModel):
    name: str
    service: str | None = None
    amount: Decimal | None = Field(default=None, gt=0)
    currency: Literal["KRW", "USD"] | None = None
    usd: Decimal | None = Field(default=None, gt=0)
    delivery_date: date | None = None
    calculated_date: bool = False
    days_min: int | None = Field(default=None, ge=0)
    days_max: int | None = Field(default=None, ge=0)
    error: str | None = None


def set_delivery_date(rate: DeliveryOption, dispatch: date) -> None:
    """Keep the destination date as quoted, or estimate from the upper transit bound."""
    if rate.error or rate.delivery_date or not rate.days_max:
        return
    remaining = rate.days_max
    if remaining > 365:
        return
    while remaining:
        dispatch += timedelta(days=1)
        if dispatch.weekday() < 5:
            remaining -= 1
    rate.delivery_date = dispatch
    rate.calculated_date = True


class DeliveryEstimate(BaseModel):
    order: Detail
    missing: list[str]
    options: list[DeliveryOption]


class DeliveryPackage(BaseModel, extra="forbid", strict=True):
    packaging_type: str = Field(min_length=1, max_length=50)
    gross: int = Field(ge=1, le=9999999)
    length: int = Field(ge=0, le=9999)
    width: int = Field(ge=0, le=9999)
    height: int = Field(ge=0, le=9999)


@router.post("/{order_id}/delivery")
def delivery(order_id: UUID, db: DB, body: DeliveryPackage | None = None) -> DeliveryEstimate:
    """Use optional measurements for this quote only. Keep route and amounts from 1C."""
    from iso3166 import countries_by_alpha2

    from app.shop.orders import provider

    order = detail(order_id, db)
    db.commit()  # Release the connection used for tracking before contacting carriers.
    weight_kg = order.weight_kg
    dimensions = (order.length, order.width, order.height)
    packaging = order.fedex_packaging
    if body is not None:
        packaging = selected_packaging(body.packaging_type)
        weight_kg = Decimal(body.gross) / 1000
        dimensions = (Decimal(body.length), Decimal(body.width), Decimal(body.height))
        if not all(dimensions) and (not packaging or any(dimensions)):
            raise HTTPException(422, "Укажите длину, ширину и высоту посылки в сантиметрах.")
    country = order.country.strip().upper()
    missing = []
    if country not in countries_by_alpha2:
        missing.append("страна получателя (двухбуквенный код)")
    if weight_kg is None or weight_kg <= 0:
        missing.append("вес посылки, кг")
    if not packaging:
        for value, label in zip(dimensions, ("длина", "ширина", "высота"), strict=True):
            if value <= 0:
                missing.append(f"{label}, см")
    result = DeliveryEstimate(order=order, missing=missing, options=[])
    if missing:
        return result

    # Only route, package and aggregate customs fields. No contact details or item IDs.
    recipient = order.recipient
    quantity = sum(item.qty for item in order.items)
    value = sum(item.amount for item in order.items)
    # Only include a customs amount for a confirmed USD invoice. For other
    # invoices request the transport rate without guessing the denomination.
    currency = "USD" if order.currency.strip().upper() in {"840", "USD"} else ""
    parcel = {
        "country": country,
        "city": recipient.city.strip(),
        "postal": recipient.postal.strip(),
        "region": recipient.region.strip(),
        "kg": str(weight_kg),
        "quantity": int(quantity) if all(
            item.qty > 0 and item.qty == int(item.qty) for item in order.items
        ) else 0,
        "value": str(value) if all(item.amount >= 0 for item in order.items) else "0",
        "currency": currency,
    }
    if packaging:
        parcel["fedex_package_type"] = packaging.code
    # Korea Post still needs actual dimensions even when FedEx uses its own package.
    if all(d > 0 for d in dimensions):
        parcel["cm"] = [str(d) for d in dimensions]
    try:
        dispatch = datetime.now(timezone(timedelta(hours=9))).date()
        rates = provider("order-rates", parcel)
        result.options = [DeliveryOption.model_validate(option) for option in rates]
        for rate in result.options:
            if "cm" not in parcel and rate.name in ("EMS", "EMS Premium"):
                rate.error = "Для расчёта укажите длину, ширину и высоту посылки."
            # Keep quote-only rates visible without offering an unsupported shipment.
            if rate.error or not rate.amount or (
                rate.service not in FEDEX_SERVICES and rate.service not in ("31", "32")
            ):
                rate.service = None
            set_delivery_date(rate, dispatch)
        if not result.options:
            raise ValueError
    except (HTTPException, TypeError, ValueError):
        raise HTTPException(503, "Сервис расчёта доставки недоступен. Повторите расчёт.") from None
    return result
