"""Append-only shipment lineage, separate from the Korea Post registration lock."""

from datetime import datetime

from sqlalchemy import DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models import now, uid


class FedexDocument(Base):
    __tablename__ = "fedex_documents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    invoice_id: Mapped[str] = mapped_column(String(36), index=True)
    # Unique for the first issue or a given predecessor. Only definite refusals release it.
    slot: Mapped[str | None] = mapped_column(String(64), unique=True)
    previous_id: Mapped[str] = mapped_column(String(36), default="")
    state: Mapped[str] = mapped_column(String(16))
    service: Mapped[str] = mapped_column(String(60))
    duties: Mapped[str] = mapped_column(String(3))
    invoice: Mapped[str] = mapped_column(String(8))
    tracking: Mapped[str] = mapped_column(String(12), default="")
    onec_sync: Mapped[str] = mapped_column(String(12), default="", index=True)
    snapshot: Mapped[str] = mapped_column(Text, deferred=True)
    # FedEx returns the original PDF only on Create. Commit it before S3 or 1C I/O.
    files: Mapped[str] = mapped_column(Text, default="", deferred=True)
    has_invoice: Mapped[bool] = mapped_column(default=False)
    warning: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)
