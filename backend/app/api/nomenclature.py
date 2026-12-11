import sqlite3
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.auth import current_user
from app.core.db import get_db
from app.shop.inventory import states, stock_values

router = APIRouter(prefix="/api/nomenclature", tags=["nomenclature"], dependencies=[Depends(current_user)])
CATALOG = Path("/data/nomenclature/catalog.sqlite")


def connection():
    try:
        db = sqlite3.connect(CATALOG.as_uri() + "?mode=ro", uri=True)
    except sqlite3.OperationalError as exc:
        raise HTTPException(503, "Каталог пока недоступен") from exc
    db.row_factory = sqlite3.Row
    return db


@router.get("/summary")
def summary():
    with closing(connection()) as db:
        return {"unique_articles": db.execute(
            "SELECT COUNT(*) FROM (SELECT DISTINCT part_number FROM articles)"
        ).fetchone()[0]}


@router.get("/models")
def catalog_models():
    with closing(connection()) as db:
        rows = db.execute("""
            SELECT id, brand, model_code, name_en, name_ko, year FROM models
            ORDER BY brand COLLATE NOCASE, name_en COLLATE NOCASE, model_code, id
        """).fetchall()
    return {"items": [dict(row) for row in rows]}


def with_stock(session, rows):
    items = [dict(r) for r in rows]
    stored = states(session, [(i["part_number"],i["nomenclature_type"]) for i in items])
    for i in items:
        stock = stock_values(i,stored.get((i["part_number"],i["nomenclature_type"])))
        i.update(stock_mode=stock["mode"],stock_available=stock["available"],
                 stock_qty=stock["quantity"] if stock["mode"]=="quantity" else None)
    return items


@router.get("")
def articles(q: str = Query("", max_length=100), after: str = Query("", max_length=100),
             limit: int = Query(50, ge=1, le=100), after_type: str | None = Query(None, max_length=100), session=Depends(get_db)):
    prefix = q.strip().upper()
    # Escape SQLite LIKE metacharacters so the user's input is always a literal prefix.
    pattern = prefix.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
    # Old clients send a number alone; new clients can resume between two types of the same number.
    cursor, values = ("part_number > ?", (after,)) if after_type is None else (
        "(part_number, nomenclature_type) > (?, ?)", (after, after_type)
    )
    with closing(connection()) as db:
        rows = db.execute(f"""
            SELECT * FROM articles WHERE part_number LIKE ? ESCAPE '!' AND {cursor}
            ORDER BY part_number, nomenclature_type LIMIT ?
        """, (pattern, *values, limit + 1)).fetchall()
    last = rows[limit - 1] if len(rows) > limit else None
    return {"items": with_stock(session, rows[:limit]),
            "next": last["part_number"] if last else None,
            "next_type": last["nomenclature_type"] if last else None}


@router.get("/article")
def article(number: str = Query(min_length=1, max_length=100),
            nomenclature_type: str | None = Query(None, max_length=100), session=Depends(get_db)):
    with closing(connection()) as db:
        if nomenclature_type is None:
            row = db.execute("""
                SELECT * FROM articles WHERE part_number=?
                ORDER BY (nomenclature_type='MOBS') DESC, nomenclature_type LIMIT 1
            """, (number.strip(),)).fetchone()
        else:
            row = db.execute("SELECT * FROM articles WHERE part_number=? AND nomenclature_type=?",
                             (number.strip(), nomenclature_type)).fetchone()
        if row is None:
            raise HTTPException(404, "Артикул не найден")
        models = db.execute("""
            SELECT m.brand,m.model_code,m.name_en,m.name_ko,m.year
            FROM article_models am JOIN models m ON m.id=am.model_id
            WHERE am.part_number=? AND am.nomenclature_type=?
            ORDER BY m.year DESC,m.brand,m.name_en,m.model_code
        """, (row["part_number"],row["nomenclature_type"])).fetchall()
        extra = {}
        if row["nomenclature_type"] in ("BSCH", "DLPH", "DNSO"):
            models.extend(db.execute("""
                SELECT NULL AS brand, NULL AS model_code, vehicle_name AS name_en,
                       NULL AS name_ko, NULLIF(source_year, 0) AS year
                FROM article_onec_model_labels
                WHERE part_number=? AND nomenclature_type=?
                ORDER BY source_year DESC, vehicle_name COLLATE NOCASE
            """, (row["part_number"], row["nomenclature_type"])))
        if row["nomenclature_type"] in ("BGWR", "BSCH", "DLPH", "DNSO"):
            numbers = db.execute("""
                SELECT compatible_number FROM article_compatible_numbers
                WHERE part_number=? AND nomenclature_type=?
                ORDER BY compatible_number
            """, (row["part_number"], row["nomenclature_type"]))
            extra["compatible_numbers"] = [item["compatible_number"] for item in numbers]
    return {"article": with_stock(session, [row])[0], "models": [dict(model) for model in models], **extra}
