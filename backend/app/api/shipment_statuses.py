"""Refresh badges for known internal document IDs without calling 1C or any carrier."""

from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.auth import current_user
from app.core.db import get_db
from app.services.delivery import ShipmentStatus, present

router = APIRouter(prefix="/api/shipment-statuses", dependencies=[Depends(current_user)])


class Batch(BaseModel):
    ids: list[UUID] = Field(min_length=1, max_length=200)


@router.post("")
def refresh(body: Batch, db: Session = Depends(get_db)):
    query = select(ShipmentStatus).where(ShipmentStatus.document_id.in_({str(i) for i in body.ids}))
    return {row.document_id: present(row) for row in db.scalars(query)}
