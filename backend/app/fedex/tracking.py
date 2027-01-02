"""Only confirmed, current labels may write to 1C. A retry never calls FedEx."""

import asyncio
import logging
from datetime import timedelta

from sqlalchemy import select

from app.core.db import SessionLocal
from app.core.security import decrypt
from app.ems.tracking import check_replacement, write_tracking
from app.fedex.model import FedexDocument
from app.models import AuditEvent, now
from app.services.onec_customers import connection_settings


def sync(db, doc, actor=None):
    if doc.state not in ("ready", "saving") or doc.onec_sync != "pending":
        return doc
    source = decrypt(doc.snapshot, doc.id)
    previous = source["current_tracking"]
    mismatch = source["confirm_mismatch"]
    package = source.get("onec_package")
    connection, _ = connection_settings(db)
    db.commit()
    status = "pending"
    if check_replacement(
        db, mismatch=mismatch, fedex=True, carrier_mismatch=source.get("carrier_mismatch", False),
        package=package is not None,
    ):
        status = write_tracking(
            connection, doc.invoice_id, source["number"], doc.tracking,
            previous, mismatch=mismatch, fedex=True, package=package,
        )
    current = db.get(FedexDocument, doc.id, populate_existing=True, with_for_update=True)
    if current.onec_sync == "pending" and current.state in ("ready", "saving"):
        current.onec_sync = status
        current.updated_at = now()
        if actor or status != "pending":
            db.add(AuditEvent(user_id=actor, action="fedex.tracking." + status, target=doc.id))
    db.commit()
    return current


def retry_pending():
    with SessionLocal() as db:
        ids = list(db.scalars(select(FedexDocument.id).where(
            FedexDocument.onec_sync == "pending",
            FedexDocument.state.in_(("ready", "saving")),
            FedexDocument.updated_at < now() - timedelta(minutes=5),
        ).order_by(FedexDocument.updated_at).limit(10)))
    for ident in ids:
        with SessionLocal() as db:
            sync(db, db.get(FedexDocument, ident))


async def retry_loop():
    while True:
        await asyncio.sleep(60)
        try:
            await asyncio.to_thread(retry_pending)
        except Exception:
            logging.getLogger("crm").warning("FedEx tracking sync pending. Will retry later.")
