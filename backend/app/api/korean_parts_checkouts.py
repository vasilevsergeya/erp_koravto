import secrets
from datetime import timedelta, timezone
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.security import token_hash
from app.core.settings import get_setting
from app.models import ShopifyCheckout, ShopifySync, now
from app.services.customers import publish_customers, structure_lock
from app.services.shopify_checkouts import link_buyer, onec_contacts

router = APIRouter(prefix="/api/webhooks/korean-parts")
TOKEN_HASH_KEY = "korean_parts.checkout_token_hash"
Amount = Annotated[Decimal, Field(ge=0, max_digits=25, decimal_places=8)]


class Line(BaseModel):
    sku: str = Field(max_length=500)
    title: str = Field(max_length=2000)
    quantity: int = Field(ge=1)
    price: Amount | None


class SourceCart(BaseModel):
    id: int = Field(gt=0)
    created_at: AwareDatetime
    updated_at: AwareDatetime
    state: Literal["active", "empty", "abandoned", "completed"]
    historically_abandoned: bool = False
    buyer: str = Field(max_length=200)
    email: str = Field(max_length=254)
    phone: str = Field(max_length=100)
    country: str = Field(max_length=2)
    items: list[Line] = Field(max_length=250)
    total: Amount | None
    shipping_amount: Amount | None = None
    currency: str = Field(pattern="^[A-Z]{3}$")


class Batch(BaseModel):
    observed_at: AwareDatetime
    rows: list[SourceCart] = Field(max_length=50)
    finished: bool = False


def source_auth(authorization: str = Header(""), db: Session = Depends(get_db)):
    prefix, _, token = authorization.partition(" ")
    expected = get_setting(db, TOKEN_HASH_KEY, "")
    if (
        prefix != "Bearer"
        or not token
        or not expected
        or not secrets.compare_digest(token_hash(token), expected)
    ):
        raise HTTPException(401, "Недействительный ключ источника")


@router.post("/checkouts", dependencies=[Depends(source_auth)])
def receive(batch: Batch, db: Session = Depends(get_db)):
    observed = batch.observed_at.astimezone(timezone.utc)
    if observed > now() + timedelta(minutes=2):
        raise HTTPException(422, "Проверьте часы источника")
    state = db.get(ShopifySync, "korean.parts", with_for_update=True)
    if state.synced_through and observed < state.synced_through:
        raise HTTPException(409, "Снимок устарел")
    if batch.rows:
        structure_lock(db)
        snapshot = onec_contacts(db)
        for row in batch.rows:
            cart = db.get(ShopifyCheckout, ("korean_parts", row.id))
            if cart is None:
                if row.state != "abandoned" and not (
                    row.state == "completed" and row.historically_abandoned
                ):
                    continue
                cart = ShopifyCheckout(
                    project="korean_parts",
                    id=row.id,
                    name=f"KP-{row.id}",
                    shopify_customer_id="",
                    match_state="pending",
                )
                db.add(cart)
            elif cart.updated_at > row.updated_at:
                continue
            cart.created_at, cart.updated_at = row.created_at, row.updated_at
            cart.source_hidden = row.state in ("active", "empty")
            if cart.source_hidden:
                continue
            cart.buyer, cart.email, cart.phone = (
                row.buyer.strip(),
                row.email.strip().lower(),
                row.phone.strip(),
            )
            cart.country, cart.currency = row.country.upper(), row.currency
            # Korean Parts sends the merchandise subtotal, unlike Shopify.
            cart.shipping_amount = row.shipping_amount
            cart.total = row.total
            if cart.total is not None and row.shipping_amount is not None:
                cart.total += row.shipping_amount
            cart.items = [item.model_dump(mode="json") for item in row.items]
            cart.completed_at = row.updated_at if row.state == "completed" else None
            link_buyer(db, cart, snapshot)
    if batch.finished:
        state.synced_through = observed
    db.commit()
    if batch.rows:
        publish_customers()
    return {
        "synced_through": int(state.synced_through.timestamp()) if state.synced_through else None
    }
