from contextlib import closing
from decimal import Decimal, ROUND_HALF_UP

from fastapi import HTTPException


from app.api.nomenclature import canonical_type, connection, stored_type
from app.shop.inventory import states, stock_values

COLUMNS = """part_number AS number, nomenclature_type AS kind, english_name AS name,
    sale_price_usd AS price, net_weight_kg AS weight, length_cm AS length,
    width_cm AS width, height_cm AS height, hs_code, model_count"""
LANGUAGES = {
    "en": "English",
    "ru": "Русский",
    "ar": "العربية",
    "fr": "Français",
    "es": "Español",
    "pt": "Português",
    "he": "עברית",
}


def cents(value):
    return int((Decimal(str(value or 0)) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def decorate(db, rows):
    keys = [(r["number"], canonical_type(r["kind"])) for r in rows]
    stock = states(db, keys)
    result = []
    for row in rows:
        item = dict(row)
        item["kind"] = canonical_type(item["kind"])
        s = stock.get((item["number"], item["kind"]))
        item["price"] = cents(item["price"])
        item.update(
            stock_values({"nomenclature_type": item["kind"], "stock_qty": item["stock_qty"]}, s)
        )
        if item["mode"] == "status":
            item["quantity"] = None
        result.append(item)
    return result


def columns(connection):
    # Older catalog exports have no exact stock yet.
    has_stock = any(r[1] == "stock_qty" for r in connection.execute("PRAGMA table_info(articles)"))
    return COLUMNS + (",stock_qty" if has_stock else ",NULL AS stock_qty")


def search(db, query, after, kind, limit=30):
    prefix = query.strip().upper().replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
    with closing(connection()) as catalog:
        catalog.execute("BEGIN")
        kind = stored_type(catalog, kind)
        rows = catalog.execute(
            f"""SELECT {columns(catalog)} FROM articles WHERE part_number LIKE ? ESCAPE '!'
            AND (part_number,nomenclature_type) > (?,?) ORDER BY part_number,nomenclature_type LIMIT ?""",
            (prefix, after, kind, limit + 1),
        ).fetchall()
    return {"items": decorate(db, rows[:limit]), "more": len(rows) > limit}


def part(db, number, kind, *, models=False):
    with closing(connection()) as catalog:
        catalog.execute("BEGIN")
        kind = stored_type(catalog, kind)
        row = catalog.execute(
            f"SELECT {columns(catalog)} FROM articles WHERE part_number=? AND nomenclature_type=?",
            (number, kind),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Part not found")
        item = decorate(db, [row])[0]
        if models:
            item["models"] = [
                dict(m)
                for m in catalog.execute(
                    """SELECT brand,name_en,year FROM article_models a
                JOIN models m ON m.id=a.model_id WHERE a.part_number=? AND a.nomenclature_type=?
                ORDER BY brand,name_en,year""",
                    (number, kind),
                )
            ]
    return item
