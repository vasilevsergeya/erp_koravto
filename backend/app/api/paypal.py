"""PayPal reporting; these endpoints cannot change an order or send a payment."""

from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, SecretStr
from sqlalchemy.orm import Session

from app.api.auth import admin_user
from app.core.db import get_db
from app.integrations.paypal import PayPalError
from app.models import User
from app.services import paypal_journal as ledger

router = APIRouter(prefix="/api", tags=["paypal"])
SETTINGS = "/settings/paypal"
MISSING = "Настройте подключение PayPal в настройках ERP."
CHANGED = "Подключение PayPal изменилось. Обновите страницу."


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    environment: Literal["live", "sandbox"]
    client_id: SecretStr = SecretStr("")
    client_secret: SecretStr = SecretStr("")


class Period(BaseModel):
    date_from: date
    date_to: date


def describe(cfg: ledger.Connection | None) -> dict:
    return {
        "configured": bool(cfg),
        "environment": cfg.environment if cfg else "live",
        "client_id_hint": "••••" + cfg.client_id[-4:] if cfg else "",
    }


def dates(start: date | None, end: date | None) -> tuple[date, date]:
    try:
        return ledger.period(start, end)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@router.get(SETTINGS + "/connection")
def get_connection(user=Depends(admin_user), db: Session = Depends(get_db)):
    return describe(ledger.connection(db))


@router.put(SETTINGS + "/connection")
def save_connection(
    body: Credentials, user: User = Depends(admin_user), db: Session = Depends(get_db)
):
    old = ledger.connection(db)
    cid, secret = (
        body.client_id.get_secret_value().strip(),
        body.client_secret.get_secret_value().strip(),
    )
    if old and old.environment == body.environment and (not cid or old.client_id == cid):
        cid, secret = old.client_id, secret or old.client_secret
    if not cid or not secret:
        raise HTTPException(422, "Для нового подключения укажите Client ID и Client Secret.")
    if any(
        len(v) > 512 or not v.isascii() or not v.isprintable() or " " in v or ":" in v
        for v in (cid, secret)
    ):
        raise HTTPException(422, "Проверьте Client ID и Client Secret.")
    cfg = ledger.Connection(body.environment, cid, secret)
    try:
        ledger.save_connection(db, old, cfg, user.id)
    except PayPalError as exc:
        raise HTTPException(502, str(exc)) from None
    except ledger.ConnectionChanged:
        raise HTTPException(409, CHANGED) from None
    return describe(cfg)


@router.post(SETTINGS + "/check")
def check(user=Depends(admin_user), db: Session = Depends(get_db)):
    cfg = ledger.connection(db)
    if not cfg:
        raise HTTPException(409, MISSING)
    db.commit()
    try:
        cfg.check()
    except PayPalError as exc:
        raise HTTPException(502, str(exc)) from None
    return {"ok": True}


@router.get("/paypal/journal")
def journal(
    date_from: date | None = None,
    date_to: date | None = None,
    direction: Literal["income", "expense", "zero"] | None = None,
    currency: str | None = Query(None, pattern="^[A-Z]{3}$"),
    q: str = Query("", max_length=120),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    user=Depends(admin_user),
    db: Session = Depends(get_db),
):
    start, end = dates(date_from, date_to)
    return ledger.journal(
        db, ledger.connection(db), start, end, direction, currency, q, page, page_size
    )


@router.post("/paypal/sync")
def synchronize(body: Period, user=Depends(admin_user), db: Session = Depends(get_db)):
    start, end = dates(body.date_from, body.date_to)
    cfg = ledger.connection(db)
    if not cfg:
        raise HTTPException(409, MISSING)
    try:
        return {"ok": True, "count": ledger.sync(db, cfg, start, end)}
    except PayPalError as exc:
        raise HTTPException(502, str(exc)) from None
    except ledger.ConnectionChanged:
        raise HTTPException(409, CHANGED) from None
