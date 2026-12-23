"""Read-only lookups for the customer and order directories."""

from fastapi import APIRouter, Depends, HTTPException
from iso4217 import Currency
from sqlalchemy import text

from app.api import onec_orders
from app.api.auth import current_user
from app.ems import valuation
from app.services.procurement_progress import REORDER

router = APIRouter(prefix="/api/directories", tags=["directories"])
order_access = [Depends(onec_orders.order_reader)]


@router.get("/customer-tags", dependencies=[Depends(current_user)])
def customer_tags(db: onec_orders.DB):
    rows = db.execute(text("""
        SELECT tag.name, count(DISTINCT c.id) AS customers
        FROM customers c
        CROSS JOIN LATERAL jsonb_array_elements_text(c.tags) AS tag(name)
        WHERE c.merged_into_id IS NULL AND btrim(tag.name) <> ''
        GROUP BY tag.name
        ORDER BY lower(tag.name), tag.name
    """))
    return {"items": [{"name": name, "count": count} for name, count in rows]}


@router.get("/order-filters", dependencies=order_access)
def order_filters(db: onec_orders.DB) -> dict[str, list[str]]:
    # 1C builds the options from all matching invoices before pagination.
    # An unfiltered single-row page is enough. Never request customer contacts.
    params = {"page": 1, "page_size": 1}
    choices = onec_orders.parse_page(onec_orders.fetch(db, params), params).filters
    if choices is None:
        raise HTTPException(503, "Для получения списка обновите расширение «Коравто» в 1С.")

    def names(values: list[str]) -> list[str]:
        return sorted({v.strip() for v in values if v.strip()}, key=str.casefold)

    return {"projects": names(choices.projects), "statuses": names(choices.statuses)}


# Keep in step with services.procurement_progress.summarize.
@router.get("/procurement-statuses", dependencies=order_access)
def procurement_statuses():
    statuses = [
        ("К закупке", "Все позиции ещё нужно заказать."),
        ("Частично распределён", "Часть позиций распределена или получена, остальные нужно заказать."),
        ("В черновиках", "Заказ распределён полностью, но есть неотправленные заявки."),
        ("Ждём товары", "Все заявки отправлены, приёмка ещё не началась."),
        ("Частично получен", "Часть товаров получена, остальные ожидаются от поставщиков."),
        (REORDER, "После отказа поставщика остались товары, которые нужно заказать повторно."),
        ("Получен", "Все товары по заказу получены."),
    ]
    return {"items": [{"name": name, "description": desc} for name, desc in statuses]}


@router.get("/currencies", dependencies=order_access)
def currencies():
    # valuation.rate refreshes the entire USD table at once, caches it and
    # applies the same freshness checks as the shipment forms.
    items = [{"code": "USD", "per_usd": "1", "as_of": None}]
    for code in sorted(currency.code for currency in Currency if currency.code != "USD"):
        pair = valuation.rate(code)
        items.append({
            "code": code,
            "per_usd": format(pair[1], "f") if pair else None,
            "as_of": pair[0].isoformat() if pair else None,
        })
    return {"items": items}
