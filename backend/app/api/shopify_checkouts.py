from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.auth import current_user
from app.core.db import get_db
from app.integrations.shopify_checkouts import SHOP
from app.models import Customer, ShopifyCheckout, ShopifySync

router = APIRouter(prefix="/api/shopify/checkouts", dependencies=[Depends(current_user)])


@router.get("")
def list_checkouts(
    status: Literal["all", "open", "completed", "archived", "conflict"] = "all",
    offset: int = Query(0, ge=0),
    limit: int = Query(40, ge=1, le=100),
    db: Session = Depends(get_db),
):
    cart = ShopifyCheckout
    conditions = {
        "all": (),
        "open": (cart.completed_at.is_(None), cart.closed_at.is_(None)),
        "completed": (cart.completed_at.is_not(None),),
        "archived": (cart.completed_at.is_(None), cart.closed_at.is_not(None)),
        "conflict": (cart.match_state == "conflict",),
    }[status]
    total = db.scalar(select(func.count()).select_from(cart).where(*conditions))
    rows = db.execute(
        select(cart, Customer.name)
        .outerjoin(Customer, Customer.id == cart.customer_id)
        .where(*conditions)
        .order_by(cart.created_at.desc(), cart.id.desc())
        .offset(offset)
        .limit(limit)
    )
    items = [
        {
            "id": str(c.id),
            "name": c.name,
            "buyer": c.buyer,
            "customer_name": customer_name,
            "customer_id": c.customer_id,
            "match": c.match_state,
            "email": c.email,
            "phone": c.phone,
            "total": c.total,
            "currency": c.currency,
            "items": c.items,
            "created_at": c.created_at,
            "status": "completed" if c.completed_at else "archived" if c.closed_at else "open",
        }
        for c, customer_name in rows
    ]
    state = db.get(ShopifySync, SHOP)
    return {
        "items": items,
        "total": total,
        "synced_through": state.synced_through,
        "syncing": state.window_end is not None,
        "error": state.error,
    }
