"""Write confirmed EMS tracking to 1C independently of postal registration and S3."""

import asyncio
import logging
from datetime import timedelta
from uuid import UUID

import httpx
from sqlalchemy import select

from app.core.db import SessionLocal
from app.core.security import decrypt
from app.ems import registration_mode
from app.ems.koreapost import POSTPAID, valid_track
from app.integrations.onec import OneCError, customer_endpoint
from app.models import AuditEvent, EmsDocument, now
from app.services.onec_customers import connection_settings

log = logging.getLogger("crm")


def confirmed_track(receipt: dict) -> str:
    track = receipt.get("tracking")
    if not isinstance(track, str) or receipt.get("prcpaymethcd") != POSTPAID:
        return ""
    return track if any(valid_track(s, track, production=True) for s in ("31", "32")) else ""


def check_replacement(
    db, *, mismatch: bool = False, fedex: bool = False, carrier_mismatch: bool = False,
    package: bool = False,
) -> bool:
    """Check 1C capabilities. Carrier support is checked only after issuance."""
    (base, username, password), _ = connection_settings(db)
    db.commit()
    if not all((base, username, password)):
        return False
    try:
        url = customer_endpoint(base).rsplit("/", 1)[0] + "/ems-tracking"
        with httpx.Client(
            auth=(username, password), trust_env=False, follow_redirects=False,
            timeout=httpx.Timeout(8, connect=3),
        ) as client:
            response = client.get(url)
        obj = response.json()
        return (
            response.status_code == 200 and isinstance(obj, dict)
            and (not fedex or obj.get("fedex_tracking_write") is True)
            and obj.get("ems_tracking_write") is True
            and obj.get("ems_tracking_replace") is True
            and (not mismatch or obj.get("ems_tracking_mismatch") is True)
            and (not carrier_mismatch or obj.get("carrier_independent_tracking") is True)
            and (not package or obj.get("tracking_package_write") is True)
        )
    except (OneCError, httpx.HTTPError, ValueError):
        return False


def write_tracking(
    connection, invoice_id: str, number: str, track: str, previous: str = "", *,
    mismatch: bool = False, fedex: bool = False, package: dict | None = None,
) -> str:
    if mismatch and not previous:
        return "conflict"
    base, username, password = connection
    if not all(connection):
        return "pending"
    try:
        url = customer_endpoint(base).rsplit("/", 1)[0] + "/ems-tracking"
        with httpx.Client(
            auth=(username, password), trust_env=False, follow_redirects=False,
            timeout=httpx.Timeout(8, connect=3),
        ) as client:
            payload: dict = dict(id=invoice_id, number=number, tracking=track)
            if fedex:
                payload["fedex_tracking"] = payload.pop("tracking")
            if previous:
                payload["previous_tracking"] = previous
            if mismatch:
                payload["confirm_mismatch"] = True
            if package is not None:
                payload["package"] = package
            response = client.post(url, json=payload)
        if response.status_code == 409:
            return "conflict"
        if response.status_code == 404 and b"invoice_not_found" in response.content:
            return "conflict"
        if response.status_code != 200:
            return "pending"
        result = response.json()
        if (
            isinstance(result, dict)
            and UUID(str(result.get("id"))) == UUID(invoice_id)
            and result.get("tracking") == track
            and (package is None or result.get("package") == package)
        ):
            return "synced"
    except (OneCError, httpx.HTTPError, ValueError):
        pass
    return "pending"


def sync_tracking(db, record, actor=None):
    """No client-supplied invoice or track. 1C accepts an identical replay under lock."""
    if (
        registration_mode() != "production"
        or record.mode != "production"
        or record.state not in ("ready", "saving")
        or record.receipt.get("replaced_by")
        or record.receipt.get("onec_sync") != "pending"
    ):
        return record
    track = confirmed_track(record.receipt)
    if not track:
        return record
    snapshot = decrypt(record.snapshot, record.id)
    if not valid_track(snapshot["parcel"]["service"], track, production=True):
        return record
    connection, _ = connection_settings(db)
    document_id, invoice_id = record.id, record.invoice_id
    db.commit()  # No pooled connection held during the request to 1C.
    previous = snapshot.get("previous_tracking", "")
    package = snapshot.get("onec_package")
    carrier_mismatch = snapshot.get("carrier_mismatch", False)
    # Never split an atomic update when 1C is offline or still runs the old service.
    if (carrier_mismatch or package is not None) and not check_replacement(
        db, carrier_mismatch=carrier_mismatch, package=package is not None,
    ):
        status = "pending"
    else:
        status = write_tracking(
            connection, invoice_id, snapshot["number"], track, previous,
            mismatch=bool(previous and snapshot.get("confirm_mismatch")), package=package,
        )
    current = db.get(EmsDocument, document_id, populate_existing=True, with_for_update=True)
    if current.receipt.get("onec_sync") == "pending" and confirmed_track(current.receipt) == track:
        current.receipt = {**current.receipt, "onec_sync": status}
        current.updated_at = now()
        if status != "pending" or actor:
            db.add(AuditEvent(user_id=actor, action="ems.tracking." + status, target=document_id))
    db.commit()
    return current


def retry_pending():
    with SessionLocal() as db:
        ids = list(db.scalars(
            select(EmsDocument.id).where(
                EmsDocument.mode == "production",
                EmsDocument.state.in_(("ready", "saving")),
                EmsDocument.receipt["onec_sync"].as_string() == "pending",
                EmsDocument.updated_at < now() - timedelta(minutes=5),
            ).order_by(EmsDocument.updated_at).limit(10)
        ))
    for ident in ids:
        with SessionLocal() as db:
            record = db.get(EmsDocument, ident)
            if record:
                sync_tracking(db, record)


async def retry_loop():
    while True:
        await asyncio.sleep(60)
        if registration_mode() == "production":
            try:
                await asyncio.to_thread(retry_pending)
            except Exception:
                log.warning("EMS tracking sync pending. Will retry later.")
