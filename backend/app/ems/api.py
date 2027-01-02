"""Staff-only EMS registration and immutable receipts."""

import base64
import hashlib
import json
import logging
import re
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.api.auth import admin_user
from app.api.inbox import writer
from app.core.config import config
from app.core.db import get_db
from app.core.security import decrypt, encrypt
from app.core.settings import direct_secret, put_setting
from app.ems import hs_codes, invoices, koreapost, money, regions, registration_mode, valuation
from app.ems.customs import Customs, customs_snapshot
from app.ems.documents import render
from app.ems.failures import save_failure, technical_error
from app.ems.hs_codes import rejected_hs
from app.ems.label import LabelFormat
from app.ems.parcel import (
    Address,
    Exporter,
    Input,
    Line,
    Parcel,
    Sender,
    ShippingOptions,
    errors,
    korean_phone,
)
from app.ems.tracking import check_replacement, confirmed_track, sync_tracking
from app.fedex.packaging import PACKAGING_TYPES, packaging_code, tracking_package
from app.models import AuditEvent, EmsDocument, uid
from app.services.delivery import DeliveryLookup, current_delivery
from app.services.storage import s3_client

router = APIRouter(prefix="/api/ems")
DB = Annotated[Session, Depends(get_db)]
# Historical encryption context. The same Korea Post contract serves both methods.
SETTINGS = "ems.development"
DEMO = UUID("00000000-0000-4000-8000-000000000001")


class Settings(Input):
    sender: Sender = Field(default_factory=Sender)
    credentials: koreapost.Credentials = Field(default_factory=koreapost.Credentials)


def settings(db):
    return Settings.model_validate(direct_secret(db, SETTINGS) or {})


def exporter(db, *, postal_defaults: Sender | None = None, model: type[Exporter] = Exporter) -> Exporter:
    """Share company details but prefer each carrier's own sender email."""
    profile = direct_secret(db, "fedex.exporter")
    if not profile:
        raise HTTPException(503, "Настройте реквизиты экспортёра Koravto в ERP.")
    try:
        sender = model.model_validate(profile)
    except ValueError:
        raise HTTPException(503, "Проверьте реквизиты экспортёра Koravto в ERP.") from None
    if postal_defaults is not None:
        sender.email = postal_defaults.email or sender.email
        sender.region = sender.region or postal_defaults.region
        if not sender.mobile:
            is_mobile = korean_phone(sender.phone)[1:2] == ("10",)
            sender.mobile = sender.phone if is_mobile else postal_defaults.mobile
    elif not sender.email:
        # Older installations only configured a shared address in EMS settings.
        sender.email = settings(db).sender.email
    return sender


def config_info(db, value, admin):
    result = {"sender": value.sender, "missing": value.credentials.missing(), "mode": registration_mode()}
    if admin:
        try:
            result["exporter"] = exporter(db, postal_defaults=value.sender)
        except HTTPException as exc:
            result["exporter_error"] = exc.detail
        result["configured"] = {k: bool(v) for k, v in value.credentials.model_dump().items()}
    return result


@router.get("/settings")
def get_config(db: DB, user=Depends(writer)):
    return config_info(db, settings(db), user.role == "admin")


@router.put("/settings")
def set_config(body: Settings, db: DB, user=Depends(admin_user)):
    previous = settings(db)
    for k, v in previous.credentials.model_dump().items():
        if not getattr(body.credentials, k):
            setattr(body.credentials, k, v)
    put_setting(db, SETTINGS, body.model_dump(), True, user.id)
    db.commit()
    return config_info(db, body, True)


class Search(Input):
    number: str = Field(min_length=1, max_length=100)


@router.post("/search")
def search(body: Search, db: DB, user=Depends(writer)):
    return invoices.request(db, number=body.number)


@router.get("/hs-codes/{heading}")
def hs_directory(heading: str, user=Depends(writer)):
    if not re.fullmatch(r"[0-9]{4}", heading):
        raise HTTPException(422, "Для поиска нужны первые четыре цифры HS-кода.")
    try:
        return hs_codes.lookup(heading)
    except hs_codes.DirectoryUnavailable:
        raise HTTPException(503, "Справочник Korea Post временно недоступен.") from None


def describe(record, db=None):
    delivery = None
    failure = record.receipt.get("failure", {})
    if db is not None and record.mode == "production" and record.state in ("ready", "saving"):
        track = confirmed_track(record.receipt)
        delivery = DeliveryLookup(db, [track]).get(record.invoice_id, track, issued=record.id)
    return {
        "id": record.id,
        "mode": record.mode,
        "state": record.state,
        "created": record.created_at,
        "tracking": record.receipt.get("tracking", ""),
        "delivery": delivery,
        "reservation": record.receipt.get("reservation") or record.receipt.get("receipt", ""),
        "previous_id": record.receipt.get("previous_id", ""),
        "replaced_by": record.receipt.get("replaced_by", ""),
        **money.amounts(record.receipt),
        "onec_sync": record.receipt.get("onec_sync", ""),
        "reference": order_reference(record.id) if record.mode == "production" else "",
        "error": failure.get("summary", record.error),
        "error_code": failure.get("code"),
        "error_stage": failure.get("stage"),
        "error_http_status": failure.get("http_status"),
        "rejected_hs": rejected_hs(record),
        "printable": record.state in ("saving", "ready"),
        "has_postage_free_label": record.receipt.get("has_postage_free_label") is True,
    }


@router.get("/documents")
def recent(db: DB, user=Depends(writer), invoice_id: UUID | None = None, offset: int = 0):
    if offset < 0:
        raise HTTPException(422, "Проверьте страницу истории.")
    stmt = select(EmsDocument)
    if registration_mode() == "production":
        stmt = stmt.where(EmsDocument.mode == "production")
    if invoice_id:
        stmt = stmt.where(EmsDocument.invoice_id == str(invoice_id))
    stmt = stmt.order_by(EmsDocument.created_at.desc(), EmsDocument.id.desc())
    # An invoice always includes its whole history, even beyond the global page size.
    if not invoice_id:
        stmt = stmt.limit(20).offset(offset)
    documents = []
    for r in db.scalars(stmt):
        saved = decrypt(r.snapshot, r.id)
        options = saved_parcel(saved).options()
        if not saved.get("itemized"):
            options["hs_code"] = saved["parcel"].get("hs_code", "8708999000")
        documents.append(dict(
            describe(r), number=saved["number"], channel=saved.get("channel", ""),
            previous_tracking=saved.get("previous_tracking", ""),
            invoice_id=r.invoice_id, country=saved["parcel"]["country"], options=options,
            rejected_lines=hs_codes.rejected_lines(saved, rejected_hs(r)),
            line_count=len(saved["parcel"]["items"]) if saved.get("itemized") else None,
        ))
    lookup = DeliveryLookup(db, (
        number for doc in documents for number in (doc["tracking"], doc["previous_tracking"])
    ))
    for doc in documents:
        if doc["mode"] == "production" and doc["printable"]:
            doc["delivery"] = lookup.get(doc["invoice_id"], doc["tracking"], issued=doc["id"])
            doc["previous_delivery"] = lookup.get(doc["invoice_id"], doc["previous_tracking"])
    return documents


def example():
    return (
        Sender(
            name="Example Parts",
            street="1 Example-ro",
            city="Incheon",
            region="Incheon",
            postal="22000",
            phone="+82 32 000 0000",
            mobile="+82 10 0000 0000",
            email="sender@example.com",
        ),
        Parcel(
            service="31",
            country="AU",
            gross=990,
            length=28,
            width=19,
            height=12,
            recipient=Address(
                name="Test Recipient",
                street="10 Example Street",
                city="Sydney",
                region="NSW",
                postal="2000",
                phone="+61 400 000 000",
                email="recipient@example.com",
            ),
            items=[
                Line(
                    part="TEST-001",
                    description="Oil filter",
                    qty=2,
                    grams=490,
                    cents=2640,
                    hs="8421231000",
                    origin="KR",
                ),
                Line(
                    part="TEST-002",
                    description="Air filter",
                    qty=1,
                    grams=310,
                    cents=1570,
                    hs="8421311000",
                    origin="KR",
                ),
            ],
        ),
    )


def order(db, ident):
    if ident == DEMO:
        sample, p = example()
        day = invoices.issue_date()
        return dict(
            number="DEMO-EMS",
            invoice_number=invoices.invoice_number("1", day),
            invoice_date=day.isoformat(),
            channel="",
            carrier="EMS",
            carrier_mismatch=False,
            packaging_type="YOUR_PACKAGING",
            date="",
            sender=Exporter(**sample.model_dump(), registration="000-00-00000"),
            parcel=p,
            blocked=[],
            demo=True,
        )
    inv, p = invoices.load(db, ident)
    amounts = valuation.options(inv)
    blocked = []
    day = invoices.issue_date()
    try:
        invoice_no = invoices.invoice_number(inv.number, day)
    except ValueError as exc:
        invoice_no = ""
        blocked.append(str(exc))
    if inv.closed:
        blocked.append("Накладная в 1С закрыта.")
    if inv.returns:
        blocked.append("В 1С есть возвраты. Проверьте состав отправки.")
    # Keep a track separate from hard blocks. Only an explicit replacement may use it.
    tracking = inv.tracking.strip()
    return dict(
        number=inv.number,
        current_tracking=tracking,
        channel=inv.channel,
        carrier=inv.carrier,
        carrier_mismatch=invoices.carrier_mismatch(inv.carrier),
        packaging_type=packaging_code(inv.fedex_package_type),
        tracking_package_write=inv.tracking_package_write,
        date=inv.date,
        sender=exporter(db, postal_defaults=settings(db).sender),
        invoice_number=invoice_no,
        invoice_date=day.isoformat(),
        parcel=p,
        item_kinds=[row.kind_name or row.kind for row in inv.items],
        blocked=blocked,
        demo=False,
        invoice_totals=valuation.invoice_totals(inv, amounts, p),
        **({"valuation": amounts} if amounts else {}),
    )


def signature(data):
    return hashlib.sha256(
        json.dumps(
            data, sort_keys=True, default=lambda model: model.model_dump(), ensure_ascii=False
        ).encode()
    ).hexdigest()


def order_reference(record_id: str) -> str:
    # NewDEV enforces 30 characters (ERR-122). Base32 keeps the full UUID in 26.
    return "ERP" + base64.b32encode(UUID(record_id).bytes).decode("ascii").rstrip("=")


class PostalAddress(Input):
    country: str = Field(max_length=2)
    postal: str = Field(max_length=20)


@router.post("/region")
def postal_region(address: PostalAddress, user=Depends(writer)):
    return {"region": regions.lookup(address.country.upper(), address.postal)}


@router.get("/invoices/{ident}")
def invoice(ident: UUID, db: DB, user=Depends(writer)):
    result = order(db, ident)
    # Sign the unmodified 1C data. Never re-infer or replace an edited region at submission.
    revision = signature(result)
    p = result["parcel"]
    origin = "onec"
    if not p.recipient.region and ident != DEMO:
        value = regions.lookup(p.country, p.recipient.postal)
        origin = "geonames" if value else "empty"
        if value:
            recipient = p.recipient.model_copy(update={"region": value})
            result["parcel"] = p.model_copy(update={"recipient": recipient})
    return dict(
        result,
        id=ident,
        region_source=origin,
        packaging_types=PACKAGING_TYPES,
        current_delivery=current_delivery(db, ident, result.get("current_tracking", "")),
        revision=revision,
        issues=errors(result["parcel"], result["sender"], pending_amounts="valuation" in result),
    )


class Issue(Input):
    packaging_type: str | None = None
    customs: Customs | None = None
    include_shipping: bool = Field(default=False, strict=True)
    amount_mode: valuation.Mode | None = None
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    mode: Literal["preview", "dev", "production"]
    parcel: Parcel
    confirm: bool = Field(default=False, strict=True)
    reissue_of: UUID | None = None
    confirm_reissue: bool = Field(default=False, strict=True)
    confirm_mismatch: bool = Field(default=False, strict=True)


def saved_parcel(data):
    # Older snapshots were always Merchandise and recorded no payment method.
    values = {"category": "Merchandise", **data["parcel"]}
    values.pop("hs_code", None)
    return Parcel.model_validate(values)


def render_record(record, *, label_only: bool = False, label_format: LabelFormat = "a4",
                  hide_postage: bool = False, invoice_only: bool = False):
    data = decrypt(record.snapshot, record.id)
    # The international label uses Latin text. Prefer the sales order when the
    # internal invoice prefix cannot be printed, keeping both IDs in the snapshot.
    order_id = data["number"]
    channel = data.get("channel", "")
    if not order_id.isascii() and channel and channel.isascii() and channel.isprintable():
        order_id = channel
    stamp = data["stamp"]
    created_at = getattr(record, "created_at", None)
    if created_at and created_at.tzinfo:
        stamp = created_at.astimezone(ZoneInfo("Asia/Seoul")).strftime("%Y-%m-%d %H:%M")
    return render(
        saved_parcel(data),
        (Exporter if "invoice_number" in data else Sender).model_validate(data["sender"]),
        order_id + "   /   " + data["reference"],
        stamp,
        record.receipt,
        label_only=label_only,
        invoice_only=invoice_only,
        label_format=label_format,
        hide_postage=hide_postage,
        invoice_number=data.get("invoice_number", ""),
        invoice_date=data["stamp"] if "invoice_number" in data else stamp,
        shipping_cents=data.get("shipping_cents"),
        show_product_ids=data.get("product_ids", False),
        legacy_hs=None if data.get("itemized") else data["parcel"].get("hs_code", "8708999000"),
        production=getattr(record, "mode", "preview") == "production",
        postpaid="category" in data["parcel"] and (
            not record.receipt.get("tracking")
            or record.receipt.get("prcpaymethcd") == koreapost.POSTPAID
        ),
    )


def bucket():
    cfg = config()
    return getattr(cfg, "catalog_media_bucket", "") or cfg.s3_bucket


def storage_key(record):
    folder = "production" if record.mode == "production" else "test"
    return f"pdf_ems/{folder}/{UUID(record.id)}.pdf"


def save(db, record):
    # The immutable, encrypted snapshot and receipt are already committed.
    # Retrying storage must neither consult 1C again nor re-submit to the carrier.
    pdf = render_record(record)
    try:
        if not bucket():
            raise ValueError
        key = storage_key(record)
        client = s3_client()
        client.put_object(
            Bucket=bucket(),
            Key=key,
            Body=pdf,
            ContentType="application/pdf",
            CacheControl="private, no-store",
            ServerSideEncryption="AES256",
        )
        saved = client.get_object(Bucket=bucket(), Key=key)["Body"].read(len(pdf) + 1)
        if saved != pdf:
            raise ValueError
        record.storage_key = key
        record.state = "ready"
        record.error = ""
    except (ValueError, BotoCoreError, ClientError, OSError):
        record.error = "Не удалось подтвердить запись в S3. Проверьте доступ к pdf_ems/."
    db.commit()
    return describe(record, db)


@router.post("/invoices/{ident}/documents")
def issue(ident: UUID, body: Issue, db: DB, user=Depends(writer)):
    register = body.mode != "preview"
    production = body.mode == "production"
    if production and ident == DEMO:
        raise HTTPException(422, "Учебную накладную нельзя зарегистрировать в Korea Post.")
    if not register and registration_mode() == "production":
        raise HTTPException(409, "Предпросмотр отключён. Обновите страницу.")
    if register and body.mode != registration_mode():
        raise HTTPException(409, "Режим EMS изменился. Обновите страницу.")
    if register and not body.confirm:
        raise HTTPException(422, "Подтвердите передачу заявки в Korea Post.")
    previous_id = str(body.reissue_of) if body.reissue_of else ""
    if bool(previous_id) != body.confirm_reissue or (previous_id and not production):
        raise HTTPException(422, "Подтвердите перевыпуск с новым треком без отмены старой заявки.")
    source = order(db, ident)
    if signature(source) != body.revision:
        raise HTTPException(409, "Данные накладной, отправитель, дата или курс изменились. Откройте накладную заново.")
    current_tracking = source.get("current_tracking", "")
    if not production and (body.confirm_mismatch or (register and current_tracking)):
        raise HTTPException(409, "Заменять трек можно только при рабочем оформлении EMS.")
    original = valuation.selected(source["parcel"], source.get("valuation"), body.amount_mode)
    p = body.parcel.for_shipping()
    if ident == DEMO and body.customs is not None:
        raise HTTPException(422, "В учебной накладной нельзя менять состав и стоимость товаров.")
    package = tracking_package(p, original, None if ident == DEMO else body.packaging_type, source)
    edited = invoices.check_lines(p, original, body.customs)
    sender = source["sender"]
    validation = errors(p, sender)
    creds = settings(db).credentials
    if register:
        if ident == DEMO and (
            body.parcel != original.model_copy(update=p.options()) or p.export_number
        ):
            raise HTTPException(422, "В демо доступны только параметры отправки без номера декларации.")
        if problems := source["blocked"] + validation + creds.missing():
            # These are generated labels only. Do not log the submitted parcel.
            logging.getLogger("crm").warning(
                "ems.validation", extra={"status": 422, "event_id": str(ident),
                                         "error_type": " · ".join(problems)}
            )
            raise HTTPException(422, "Проверьте поля. " + " · ".join(problems[:15]))
    data = dict(
        itemized=True, product_ids=True, number=source["number"],
        **package,
        invoice_number=source["invoice_number"],
        sender=sender.model_dump(), parcel=p.model_dump(),
        **customs_snapshot(p, edited, body.customs),
    )
    if body.include_shipping:
        data["shipping_cents"] = valuation.checked_shipping(source, body.amount_mode, p)
        data["invoice_totals"] = source["invoice_totals"]
    if production and source.get("carrier_mismatch"):
        data["carrier_mismatch"] = True
    if body.amount_mode:
        data.update(valuation=source["valuation"], amount_mode=body.amount_mode)
    record_id = uid()
    reference = order_reference(record_id)
    # Changing dimensions, service, address or credentials cannot bypass the lock.
    fp = (
        signature(["production", str(ident)])
        if production else
        signature([str(ident), body.mode, data, signature(creds.model_dump()) if register else ""])
    )
    data.update(
        channel=source["channel"],
        reference=reference,
        stamp=source["invoice_date"],
    )
    link = {}
    # The signed invoice binds consent to the actual 1C value shown in the dialog.
    # Never accept a previous tracking number from the client.
    erp_tracking = ""
    if current_tracking and body.confirm_mismatch:
        if not check_replacement(db, mismatch=True):
            raise HTTPException(409, "1С не подтвердила замену другого трека. Заявка не отправлена.")
    elif previous_id and current_tracking and not check_replacement(db):
        raise HTTPException(409, "1С не подтвердила возможность замены трека. Заявка не отправлена.")
    if previous_id:
        previous = db.get(EmsDocument, previous_id, populate_existing=True, with_for_update=True)
        if (
            not previous or previous.invoice_id != str(ident) or previous.mode != "production"
            or previous.state != "ready" or not previous.storage_key
            or previous.receipt.get("replaced_by")
            or previous.receipt.get("onec_sync") not in ("synced", "conflict")
            or not confirmed_track(previous.receipt)
            or decrypt(previous.snapshot, previous.id)["number"] != source["number"]
        ):
            raise HTTPException(409, "Сверьте основной трек и накладную в 1С. Заявка не отправлена.")
        erp_tracking = confirmed_track(previous.receipt)
        link["previous_id"] = previous_id
        fp = signature(["production", str(ident), previous_id])
    if production and (current_tracking != erp_tracking) != body.confirm_mismatch:
        raise HTTPException(409, "Сверьте трек в 1С и подтвердите расхождение. Заявка не отправлена.")
    if production and current_tracking:
        data["previous_tracking"] = current_tracking
    if body.confirm_mismatch:
        data["confirm_mismatch"] = True
        link["mismatch_confirmed"] = True
    created = db.scalar(
        insert(EmsDocument)
        .values(
            id=record_id,
            invoice_id=str(ident),
            fingerprint=fp,
            mode=body.mode,
            receipt=link if register else {"has_postage_free_label": True},
            snapshot=encrypt(data, record_id),
            state="requesting" if register else "saving",
        )
        .on_conflict_do_nothing()
        .returning(EmsDocument.id)
    )
    if not created:
        old = db.scalar(select(EmsDocument).where(EmsDocument.fingerprint == fp).with_for_update())
        if old is None:
            raise HTTPException(409, "Обновите список документов и проверьте результат заявки.")
        if production:
            return dict(describe(old, db), existing=True)
        if old.state != "rejected":
            return dict(describe(old, db), issues=validation)
        old.state = "requesting"
        old.error = ""
        old.receipt = {}
        record_id = old.id
        snapshot = decrypt(old.snapshot, old.id)
        reference = snapshot["reference"]
        if len(reference) > 30:
            # Only an explicitly rejected legacy request may change its reference.
            reference = order_reference(record_id)
            snapshot["reference"] = reference
            old.snapshot = encrypt(snapshot, record_id)
    action = "ems.reissue" if previous_id else "ems." + body.mode
    db.add(AuditEvent(user_id=user.id, action=action, target=record_id))
    if body.confirm_mismatch:
        db.add(AuditEvent(user_id=user.id, action="ems.tracking.mismatch_confirmed", target=record_id))
    db.commit()
    if register:
        fx = money.delivery_rate() if production else ""
        try:
            apply = koreapost.apply_production if production else koreapost.apply_dev
            receipt = apply(creds, p, sender, reference)
            if production and (previous_id or current_tracking) and (
                not confirmed_track(receipt) or receipt["tracking"] in (current_tracking, erp_tracking)
            ):
                raise koreapost.PostalError(
                    "NO_NEW_TRACK", "EMS не вернула новый подтверждённый трек."
                )
        except Exception as exc:
            record = db.get(EmsDocument, record_id)
            rejected = isinstance(exc, (koreapost.Rejection, koreapost.ContractError))
            record.state = "rejected" if rejected else "uncertain"
            if rejected and production:
                # Only a definitive refusal releases the lock for a corrected request.
                record.fingerprint = signature(["rejected", record_id])
            save_failure(record, technical_error(exc), creds)
            db.commit()
            return describe(record, db)
        record = db.get(EmsDocument, record_id)
        if production:
            if previous_id:
                # The carrier accepted the new application. Keep the old PDF and postal
                # application intact, and switch the ERP pointer in this transaction.
                previous = db.get(EmsDocument, previous_id, populate_existing=True, with_for_update=True)
                previous.receipt = {**previous.receipt, "replaced_by": record_id}
            receipt = {**receipt, **link, "onec_sync": "pending", "usd_per_krw": fx}
        # Mark new issues only. Reprints, retries and old documents keep their own options.
        record.receipt = {**receipt, "has_postage_free_label": True}
        record.state = "saving"
        db.commit()
        if production:
            sync_tracking(db, record, user.id)
    return dict(save(db, db.get(EmsDocument, record_id)), issues=validation)


@router.post("/documents/{ident}/sync-tracking")
def retry_tracking(ident: UUID, db: DB, user=Depends(writer)):
    record = db.get(EmsDocument, str(ident))
    if (
        registration_mode() != "production" or not record or record.mode != "production"
        or record.receipt.get("replaced_by")
        or record.state not in ("ready", "saving") or not confirmed_track(record.receipt)
        or record.receipt.get("onec_sync") not in ("pending", "synced")
    ):
        raise HTTPException(409, "Запись трека недоступна. Сверьте накладную в 1С.")
    return describe(sync_tracking(db, record, user.id), db)


@router.post("/documents/{ident}/regenerate")
def regenerate(
    ident: UUID, db: DB, options: ShippingOptions | None = None, user=Depends(writer)
):
    """Refresh the invoice into a new preview, without creating a postal application."""
    if registration_mode() == "production":
        raise HTTPException(409, "Для повторной печати откройте готовую квитанцию.")
    previous = db.get(EmsDocument, str(ident))
    if not previous or previous.state not in ("ready", "saving"):
        raise HTTPException(409, "Сформировать новую версию можно только для готового PDF.")
    invoice_id = UUID(previous.invoice_id)
    previous_data = decrypt(previous.snapshot, previous.id)
    before = saved_parcel(previous_data)
    source = order(db, invoice_id)
    if source.get("valuation"):
        raise HTTPException(409, "Откройте накладную заново и проверьте суммы в USD.")
    p = source["parcel"].model_copy(update=options.model_dump() if options else before.options())
    edited = previous_data.get("customs_edited", False)
    if edited:
        p.items = before.items
    # A missing region was sometimes supplied by the manager. Keep it only
    # while the destination is unchanged. 1C wins when it supplies a region.
    dest = p.recipient
    old = before.recipient
    if (
        not dest.region
        and p.country == before.country
        and (dest.postal, dest.city, dest.street) == (old.postal, old.city, old.street)
    ):
        dest.region = old.region
    new_id = uid()
    data = dict(
        number=source["number"],
        invoice_number=source["invoice_number"],
        channel=source["channel"],
        sender=source["sender"].model_dump(),
        parcel=p.model_dump(),
        reference=order_reference(new_id),
        stamp=source["invoice_date"],
        itemized=True,
        product_ids=True,
        regenerated_from=str(ident),
        **customs_snapshot(p, edited),
    )
    if edited:
        for key in ("unit_usd", "rounding_cents", "source_indices"):
            if key in previous_data:
                data[key] = previous_data[key]
    if "shipping_cents" in previous_data:
        data["shipping_cents"] = valuation.checked_shipping(source, None, p)
        data["invoice_totals"] = source["invoice_totals"]
    record = EmsDocument(
        id=new_id,
        invoice_id=str(invoice_id),
        fingerprint=signature(["regenerate", str(ident), new_id]),
        mode="preview",
        snapshot=encrypt(data, new_id),
        receipt={"has_postage_free_label": True},
        state="saving",
    )
    db.add(record)
    db.add(AuditEvent(user_id=user.id, action="ems.regenerate", target=new_id))
    db.commit()
    return dict(save(db, record), issues=errors(p, source["sender"]))


@router.post("/documents/{ident}/save")
def retry_storage(ident: UUID, db: DB, user=Depends(writer)):
    record = db.get(EmsDocument, str(ident), with_for_update=True)
    if not record or record.state not in ("ready", "saving"):
        raise HTTPException(409, "Документ пока недоступен.")
    if record.state == "ready":
        return describe(record, db)
    db.add(AuditEvent(user_id=user.id, action="ems.retry_storage", target=record.id))
    return save(db, record)


def _printable_record(ident: UUID, db: Session, user, *, hide_postage: bool | None = None):
    record = db.get(EmsDocument, str(ident))
    if not record or record.state not in ("ready", "saving"):
        raise HTTPException(404, "Документ недоступен.")
    if hide_postage and record.receipt.get("has_postage_free_label") is not True:
        raise HTTPException(404, "AWB EMS без доставки недоступна для этого выпуска.")
    db.add(AuditEvent(user_id=user.id, action="ems.open_pdf", target=record.id))
    db.commit()
    return record


def _pdf_response(ident: UUID, record: EmsDocument, form: str, content: bytes):
    mark = "" if record.mode == "production" else "TEST-"
    return Response(
        content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="EMS-{form}{mark}{ident}.pdf"',
            "Cache-Control": "private, no-store",
        },
    )


@router.get("/documents/{ident}/invoice.pdf")
def invoice_pdf(ident: UUID, db: DB, user=Depends(writer)):
    record = _printable_record(ident, db, user)
    return _pdf_response(ident, record, "INVOICE-", render_record(record, invoice_only=True))


@router.get("/documents/{ident}/pdf")
def pdf(
    ident: UUID, db: DB, user=Depends(writer), label_only: bool = False,
    label_format: LabelFormat = "a4", hide_postage: bool | None = None,
):
    if (label_format != "a4" or hide_postage) and not label_only:
        raise HTTPException(422, "Для выбранного формата откройте отдельный бланк EMS.")
    record = _printable_record(ident, db, user, hide_postage=hide_postage)
    if hide_postage is None:
        hide_postage = label_only and record.receipt.get("has_postage_free_label") is True
    if label_only:
        # Keep archived PDFs immutable. Even old snapshots can use the current form.
        content = render_record(record, label_only=True, label_format=label_format,
                                hide_postage=hide_postage)
    elif record.state == "ready":
        try:
            if record.storage_key != storage_key(record):
                raise ValueError
            content = (
                s3_client()
                .get_object(Bucket=bucket(), Key=record.storage_key)["Body"]
                .read(4000001)
            )
            if not content.startswith(b"%PDF-") or len(content) > 4000000:
                raise ValueError
        except (BotoCoreError, ClientError, ValueError, OSError):
            content = render_record(record)
    else:
        content = render_record(record)
    prefixes = {"a4": "LABEL-", "label_printer": "LABEL-PRINTER-", "small_label": "SMALL-LABEL-"}
    form = prefixes[label_format] if label_only else ""
    if hide_postage:
        form += "NO-POSTAGE-"
    return _pdf_response(ident, record, form, content)
