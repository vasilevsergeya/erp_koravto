import sqlite3
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.settings import pricing_expression
from app.services.parts_pricing import SaleFormula, amount_usd, catalog_articles

# Only /api/* and /health reach the CRM API through Caddy.
router = APIRouter(prefix="/internal/parts-pricing", include_in_schema=False)
Won = Annotated[int | None, Query(ge=0, le=10**18)]


@router.get("/mobis")
def mobis_sale_prices(
    part_number: Annotated[str, Query(min_length=1, max_length=40, pattern=r"^[A-Z0-9.]+$")],
    hyundai: Won = None,
    kia: Won = None,
    db: Session = Depends(get_db),
) -> dict[str, str | None]:
    formula = SaleFormula.parse(pricing_expression(db))
    try:
        markup = catalog_articles(part_number).get("MOBS", {}).get("markup", 0)
    except (OSError, sqlite3.Error, ValueError):
        raise HTTPException(503, "Общий каталог недоступен") from None
    return {
        "sale_usd_HYUNDAI": amount_usd(formula, hyundai, markup),
        "sale_usd_KIA": amount_usd(formula, kia, markup),
    }
