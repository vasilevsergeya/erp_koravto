"""Authenticated order-based FedEx issuance and private, versioned PDF archive."""

import base64
import re
from typing import Annotated, Literal
from uuid import UUID

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.api.inbox import writer
from app.core.db import get_db
from app.core.security import decrypt, encrypt
from app.ems import invoices, regions, valuation
from app.ems.api import DEMO, bucket, exporter, order_reference, signature
from app.ems.customs import customs_snapshot
from app.ems.documents import render
from app.fedex.address import ADDRESS_CHARS, FedexExporter, form_street, street_lines
from app.fedex.model import FedexDocument as Doc
from app.fedex.packaging import (
    PACKAGING_TYPES,
    packaging_code,
    selected_packaging,
    standard_packaging,
    tracking_package,
)
from app.fedex.shipment import (
    SERVICES,
    SHIPMENT_PURPOSES,
    Issue,
    Package,
    errors,
    identifiers,
    manual_invoice_requirements,
    pdf_bytes,
    receipt,
    shipment,
    shipment_charge,
    shipment_ids,
    with_part_numbers,
)
from app.fedex.tracking import sync
from app.models import AuditEvent, uid
from app.services.delivery import DeliveryLookup, current_delivery
from app.services.storage import s3_client
from app.shop.orders import provider

router = APIRouter(prefix="/api/fedex")
DB = Annotated[Session, Depends(get_db)]
REJECTION_PREFIX = "Заявка отклонена. Код FedEx "
WEIGHT_REJECTION = "COMMODITYWEIGHT.GREATERTHAN.PACKAGEWEIGHT"


def source(db, ident):
    if ident == DEMO:
        raise HTTPException(422, "Для FedEx нужна расходная накладная 1С.")
    inv, p = invoices.load(db, ident)
    amounts = valuation.options(inv)
    sender = exporter(db, model=FedexExporter)
    day = invoices.issue_date()
    blocked = []
    invoice_no = ""
    try:
        invoice_no = invoices.invoice_number(inv.number, day)
    except ValueError as exc:
        blocked.append(str(exc))
    # Preserve the signed index of every line. Only retained rows need a SKU.
    product_ids: list[dict[str, str] | None] = []
    for pos, row in enumerate(inv.items, 1):
        try:
            product_ids.append(identifiers(row, pos))
        except ValueError:
            product_ids.append(None)
    if inv.closed or inv.returns:
        blocked.append("Накладная закрыта или есть возвраты. Проверьте заказ в 1С.")
    packaging = standard_packaging(inv.fedex_package_type)
    result = dict(number=inv.number, channel=inv.channel, carrier=inv.carrier,
                  packaging_type=packaging_code(inv.fedex_package_type),
                  tracking_package_write=inv.tracking_package_write,
                  invoice_number=invoice_no, invoice_date=day.isoformat(), product_ids=product_ids,
                  carrier_mismatch=invoices.carrier_mismatch(inv.carrier, fedex=True),
                  current_tracking=inv.tracking.strip(), sender=sender, blocked=blocked,
                  parcel=p.model_dump(include=set(Package.model_fields)))
    # Older 1C extensions only return the merged recipient.street. Keep EMS untouched.
    result["parcel"]["recipient"]["street"] = form_street(inv.fedex_street_lines, p.recipient.street)
    result["invoice_totals"] = valuation.invoice_totals(inv, amounts, p)
    if packaging:
        result["packaging"] = packaging
    result["shipment_purposes"] = SHIPMENT_PURPOSES
    if amounts:
        result["valuation"] = amounts
    result["revision"] = signature(result)
    return result, p


@router.get("/invoices/{ident}")
def invoice(ident: UUID, db: DB, user=Depends(writer)):
    info, p = source(db, ident)
    suggestion = "" if p.recipient.region else regions.lookup(p.country, p.recipient.postal)
    if suggestion:
        info["parcel"]["recipient"]["region"] = suggestion
    return dict(info, id=ident, services=SERVICES, suggested=bool(suggestion),
                packaging_types=PACKAGING_TYPES,
                address_chars=ADDRESS_CHARS, sender_street_lines=street_lines(info["sender"].street),
                current_delivery=current_delivery(db, ident, info["current_tracking"]),
                manual_invoice=manual_invoice_requirements(p.country))


def describe(doc, lookup=None):
    # Keep the original refusal for support and translate earlier refusals too.
    warning = doc.warning
    if doc.state == "rejected" and warning == REJECTION_PREFIX + WEIGHT_REJECTION:
        warning = (
            "Суммарный вес товаров превышает вес посылки. "
            "Нажмите «Подогнать под общий вес», проверьте вес каждой позиции "
            "и повторите выпуск квитанции."
        )
    return dict(
        id=doc.id, created=doc.created_at, state=doc.state, tracking=doc.tracking,
        delivery=lookup.get(doc.invoice_id, doc.tracking, issued=doc.id)
        if lookup and doc.state in ("ready", "saving", "cancelled") else None,
        service=SERVICES.get(doc.service, doc.service), duties=doc.duties, invoice=doc.invoice,
        previous_id=doc.previous_id, onec_sync=doc.onec_sync, warning=warning,
        reference=order_reference(doc.id), has_invoice=doc.has_invoice,
    )


@router.get("/invoices/{ident}/documents")
def history(ident: UUID, db: DB, user=Depends(writer)):
    docs = list(db.scalars(select(Doc).where(
        Doc.invoice_id == str(ident)
    ).order_by(Doc.created_at.desc(), Doc.id.desc())))
    lookup = DeliveryLookup(db, (doc.tracking for doc in docs))
    return [describe(doc, lookup) for doc in docs]


def describe_saved(db, doc):
    return describe(doc, DeliveryLookup(db, [doc.tracking]))


def archive(db, ident):
    doc = db.get(Doc, ident, populate_existing=True, with_for_update=True)
    if doc.state != "saving":
        return doc
    files = decrypt(doc.files, "fedex:" + doc.id)
    try:
        storage = s3_client()
        for kind, encoded in files.items():
            pdf = pdf_bytes(encoded)
            obj = dict(Bucket=bucket(), Key=f"pdf_ems/fedex/{doc.id}/{kind}.pdf")
            storage.put_object(**obj, Body=pdf, ContentType="application/pdf",
                               CacheControl="private, no-store", ServerSideEncryption="AES256")
            if storage.get_object(**obj)["Body"].read(len(pdf) + 1) != pdf:
                raise ValueError
        doc.state = "ready"
    except (ValueError, BotoCoreError, ClientError, OSError, RuntimeError):
        # The encrypted original is printable even when the object store is unavailable.
        pass
    db.commit()
    return doc


@router.post("/invoices/{ident}/documents")
def issue(ident: UUID, body: Issue, db: DB, user=Depends(writer)):
    if not body.confirm or body.service not in SERVICES:
        raise HTTPException(422, "Выберите услугу и подтвердите выпуск FedEx.")
    if bool(body.reissue_of) != body.confirm_reissue:
        raise HTTPException(422, "Подтвердите перевыпуск квитанции.")
    info, original = source(db, ident)
    if info["revision"] != body.revision:
        raise HTTPException(409, "Данные или дата инвойса изменились. Обновите форму.")
    original = valuation.selected(original, info.get("valuation"), body.amount_mode)
    p = body.parcel.as_parcel().for_shipping()
    if p.country != original.country:
        raise HTTPException(409, "Страна доставки должна совпадать с 1С.")
    if body.invoice == "ETD" and manual_invoice_requirements(p.country):
        raise HTTPException(422, "Для этой страны FedEx не создаёт инвойс. Выберите Manual Invoice.")
    edited = invoices.check_lines(p, original, body.customs)
    shipping_cents = valuation.checked_shipping(info, body.amount_mode, p) if body.include_shipping else None
    sender = info["sender"]
    code = body.packaging_type if body.packaging_type is not None else info["packaging_type"]
    packaging = selected_packaging(code)
    package = tracking_package(p, original, body.packaging_type, info, fedex=True)
    if packaging and body.packaging_type is None:
        # Older forms never confirmed measured sides for a branded package.
        p = p.model_copy(update=dict(length=0, width=0, height=0))
    problems = info["blocked"] + errors(p, sender, packaging=packaging)
    if body.incoterms == "DAP" and not p.recipient.email:
        problems.append("Для DAP укажите email получателя для оплаты пошлин.")
    if problems:
        raise HTTPException(422, " · ".join(problems[:15]))
    # Keep manual invoice lines and the saved address consistent with the final edits.
    p.recipient.street = "\n".join(street_lines(p.recipient.street))
    # Validate the original name and part separately before adding the suffix.
    p = with_part_numbers(p)
    doc_id = uid()
    ref = order_reference(doc_id)
    try:
        product_ids = shipment_ids(p, info["product_ids"], body.customs)
        request = shipment(p, sender, body, ref, info["invoice_number"],
                           info["invoice_date"], product_ids, shipping_cents=shipping_cents,
                           packaging=packaging)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    previous_id = str(body.reissue_of or "")
    old_track = ""
    if previous_id:
        previous = db.get(Doc, previous_id, populate_existing=True, with_for_update=True)
        if (not previous or previous.invoice_id != str(ident) or previous.state != "ready"
                or previous.onec_sync == "pending"
                or decrypt(previous.snapshot, previous.id)["number"] != info["number"]):
            raise HTTPException(409, "Квитанция изменилась или ещё сохраняется. Обновите историю.")
        old_track = previous.tracking
    current = info["current_tracking"]
    if (current != old_track) != body.confirm_mismatch:
        raise HTTPException(409, "Сверьте трек 1С с историей ERP и подтвердите расхождение.")
    snapshot = dict(
        number=info["number"], current_tracking=current, confirm_mismatch=body.confirm_mismatch,
        carrier_mismatch=info["carrier_mismatch"],
        invoice_number=info["invoice_number"], product_ids=product_ids, incoterms=body.incoterms,
        **customs_snapshot(p, edited, body.customs),
        shipment_purpose=body.shipment_purpose, sender=sender.model_dump(),
        packaging_type=request["packagingType"],
        **package,
        parcel=p.model_dump(include=set(Package.model_fields)), stamp=request["shipDateStamp"],
    )
    if body.include_shipping:
        snapshot.update(shipping_cents=shipping_cents, invoice_totals=info["invoice_totals"])
    if body.amount_mode:
        snapshot.update(valuation=info["valuation"], amount_mode=body.amount_mode)
    # Commit the unique reservation BEFORE transport. A second click, stale tab, timeout
    # or crashed process cannot trigger another billable shipment.
    slot = signature(["fedex", str(ident), previous_id])
    created = db.scalar(insert(Doc).values(
        id=doc_id, invoice_id=str(ident), slot=slot, previous_id=previous_id, state="requesting",
        service=body.service, duties=body.incoterms, invoice=body.invoice,
        snapshot=encrypt(snapshot, doc_id),
    ).on_conflict_do_nothing().returning(Doc.id))
    if not created:
        raise HTTPException(409, "Выпуск уже запрошен. Проверьте историю квитанций.")
    actor = user.id
    action = "fedex.reissue" if previous_id else "fedex.issue"
    db.add(AuditEvent(user_id=actor, action=action, target=doc_id))
    db.commit()
    try:
        result = provider("fedex-ship", {"reference": ref, "shipment": request})
        if re.fullmatch(r"[A-Z0-9._-]{1,90}", result.get("rejected", "")):
            doc = db.get(Doc, doc_id)
            doc.state = "rejected"
            doc.slot = None
            doc.warning = REJECTION_PREFIX + result["rejected"]
            db.commit()
            return describe(doc)
        track, files, codes = receipt(result, {old_track, current}, body.service)
    except (HTTPException, ValueError, TypeError, KeyError, AttributeError, IndexError):
        track, files, codes = "", {}, []
    doc = db.get(Doc, doc_id)
    doc.tracking = track
    if not files.get("label"):
        doc.state = "uncertain"
        doc.warning = "FedEx не подтвердил трек и PDF вместе. Сверьте отправку по ссылочному номеру. Повтор заблокирован."
        db.commit()
        return describe(doc)

    notices = []
    if body.invoice == "MANUAL":
        try:
            manual = render(p, sender, ref, request["shipDateStamp"], {"tracking": track},
                            invoice_number=info["invoice_number"], fedex_products=product_ids,
                            production=True, postpaid=False, fedex_terms=body.incoterms,
                            fedex_packaging=packaging.name if packaging else "",
                            fedex_purpose=body.shipment_purpose,
                            shipping_cents=shipping_cents)
            files["invoice"] = base64.b64encode(manual).decode("ascii")
        except Exception:
            notices.append("Не удалось подготовить копию инвойса ERP. Приложите свой документ.")
    elif "invoice" not in files:
        notices.append("Копия инвойса ETD не получена. Сверьте документы в FedEx до отправки.")
    if codes:
        notices.append("Сообщения FedEx — " + ", ".join(codes[:8]))
    doc.warning = " ".join(notices)
    charge = shipment_charge(result["output"]["transactionShipments"][0])
    if charge:
        # Persist only the carrier amount alongside the immutable issue data.
        doc.snapshot = encrypt({**snapshot, "carrier_charge": charge}, doc_id)
    doc.files = encrypt(files, "fedex:" + doc_id)
    doc.has_invoice = "invoice" in files
    doc.state = "saving"
    doc.onec_sync = "pending"
    if previous_id:
        # Local history only. Never cancel a booking with the carrier.
        previous = db.get(Doc, previous_id, populate_existing=True, with_for_update=True)
        previous.state = "cancelled"
        db.add(AuditEvent(user_id=actor, action="fedex.cancel_local", target=previous_id))
    db.commit()
    sync(db, doc, actor)
    return describe_saved(db, archive(db, doc_id))


@router.post("/documents/{ident}/save")
def retry_storage(ident: UUID, db: DB, user=Depends(writer)):
    doc = db.get(Doc, str(ident))
    if not doc or doc.state not in ("ready", "saving"):
        raise HTTPException(409, "Документ недоступен.")
    return describe_saved(db, archive(db, doc.id))


@router.post("/documents/{ident}/sync-tracking")
def retry_tracking(ident: UUID, db: DB, user=Depends(writer)):
    doc = db.get(Doc, str(ident))
    if not doc or doc.state not in ("ready", "saving") or doc.onec_sync != "pending":
        raise HTTPException(409, "Повторная запись недоступна. Сверьте трек в 1С.")
    return describe_saved(db, sync(db, doc, user.id))


@router.get("/documents/{ident}/{kind}.pdf")
def pdf(ident: UUID, kind: Literal["label", "invoice"], db: DB, user=Depends(writer)):
    doc = db.get(Doc, str(ident))
    if not doc or doc.state not in ("saving", "ready", "cancelled"):
        raise HTTPException(404, "Документ недоступен.")
    files = decrypt(doc.files, "fedex:" + doc.id)
    if kind not in files:
        raise HTTPException(404, "Документ недоступен.")
    contents = pdf_bytes(files[kind])
    db.add(AuditEvent(user_id=user.id, action="fedex.open_" + kind, target=doc.id))
    db.commit()
    mark = "CANCELLED-" if doc.state == "cancelled" else ""
    return Response(contents, media_type="application/pdf", headers={
        "Content-Disposition": f'inline; filename="FedEx-{mark}{doc.tracking}-{kind}.pdf"',
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
    })
