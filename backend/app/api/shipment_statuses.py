"""Refresh badges for known internal document IDs without calling 1C or any carrier."""

from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.auth import current_user
from app.core.db import get_db
from app.services.delivery import LABELS, ShipmentStatus, present
from app.services.delivery_history import ShipmentStatusChange

router = APIRouter(prefix="/api/shipment-statuses", dependencies=[Depends(current_user)])


class Batch(BaseModel):
    ids: list[UUID] = Field(min_length=1, max_length=200)


@router.post("")
def refresh(body: Batch, db: Session = Depends(get_db)):
    query = select(ShipmentStatus).where(ShipmentStatus.document_id.in_({str(i) for i in body.ids}))
    return {row.document_id: present(row) for row in db.scalars(query)}


@router.get("/{document_id}/history")
def history(document_id: UUID, db: Session = Depends(get_db)):
    """Read only the selected label. Never query a carrier on opening the dialog."""
    ident = str(document_id)
    row = db.get(ShipmentStatus, ident)
    change = ShipmentStatusChange
    query = select(change).where(change.document_id == ident).order_by(change.position.desc())
    return {
        "document_id": ident,
        "tracking": row.tracking if row else None,
        "events": [
            {
                "status": entry.status,
                "label": LABELS.get(entry.status, LABELS["unknown"]),
                "event_at": entry.event_at,
                "checked_at": entry.checked_at,
                "source": entry.source,
            }
            for entry in db.scalars(query)
        ] if row else [],
    }
