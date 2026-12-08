"""Storefront records use the same PostgreSQL transaction and customer as the CRM."""

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models import now, uid


class Stock(Base):
    __tablename__ = "shop_stock"
    number: Mapped[str] = mapped_column(String(100), primary_key=True)
    kind: Mapped[str] = mapped_column(String(40), primary_key=True)
    mode: Mapped[str] = mapped_column(String(12))
    quantity: Mapped[int] = mapped_column(BigInteger)
    available: Mapped[bool] = mapped_column(Boolean)
    version: Mapped[int] = mapped_column(Integer, default=1)


class Quote(Base):
    __tablename__ = "shop_quotes"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    items: Mapped[list] = mapped_column(JSONB)
    address: Mapped[dict] = mapped_column(JSONB)
    options: Mapped[list] = mapped_column(JSONB)
    expires: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class Order(Base):
    __tablename__ = "shop_orders"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    ticket: Mapped[str] = mapped_column(String(64), unique=True)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    email: Mapped[str] = mapped_column(String(254))
    address: Mapped[dict] = mapped_column(JSONB)
    items: Mapped[list] = mapped_column(JSONB)
    shipping: Mapped[dict] = mapped_column(JSONB)
    shipments: Mapped[list] = mapped_column(JSONB, default=list)
    total: Mapped[int] = mapped_column(BigInteger)
    credit: Mapped[int] = mapped_column(BigInteger)
    state: Mapped[str] = mapped_column(String(24), index=True)
    paypal_id: Mapped[str | None] = mapped_column(String(80), unique=True)
    capture_id: Mapped[str | None] = mapped_column(String(80), unique=True)
    expires: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)


class Entry(Base):
    __tablename__ = "shop_ledger"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    order_id: Mapped[str | None] = mapped_column(ForeignKey("shop_orders.id"))
    reference: Mapped[str] = mapped_column(String(200), unique=True)
    amount: Mapped[int] = mapped_column(BigInteger)
    reason: Mapped[str] = mapped_column(String(32))
    created: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Refund(Base):
    __tablename__ = "shop_refunds"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    amount: Mapped[int] = mapped_column(BigInteger)
    state: Mapped[str] = mapped_column(String(16), default="requested")
    payment_reference: Mapped[str | None] = mapped_column(String(160), unique=True)
    created: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
