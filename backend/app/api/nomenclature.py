import sqlite3
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.auth import current_user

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
        # part_number is the primary key, including for parts shared by several models.
        return {"unique_articles": db.execute("SELECT COUNT(*) FROM articles").fetchone()[0]}


@router.get("/models")
def catalog_models():
    with closing(connection()) as db:
        rows = db.execute("""
            SELECT id, brand, model_code, name_en, name_ko, year FROM models
            ORDER BY brand COLLATE NOCASE, name_en COLLATE NOCASE, model_code, id
        """).fetchall()
    return {"items": [dict(row) for row in rows]}


@router.get("")
def articles(q: str = Query("", max_length=100), after: str = Query("", max_length=100),
             limit: int = Query(50, ge=1, le=100)):
    prefix = q.strip().upper()
    # Escape SQLite LIKE metacharacters so the user's input is always a literal prefix.
    pattern = prefix.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
    with closing(connection()) as db:
        rows = db.execute("""
            SELECT * FROM articles WHERE part_number LIKE ? ESCAPE '!' AND part_number > ?
            ORDER BY part_number LIMIT ?
        """, (pattern, after, limit + 1)).fetchall()
    return {"items": [dict(row) for row in rows[:limit]],
            "next": rows[limit - 1]["part_number"] if len(rows) > limit else None}


@router.get("/article")
def article(number: str = Query(min_length=1, max_length=100)):
    with closing(connection()) as db:
        row = db.execute("SELECT * FROM articles WHERE part_number=?", (number.strip(),)).fetchone()
        if row is None:
            raise HTTPException(404, "Артикул не найден")
        models = db.execute("""
            SELECT m.brand,m.model_code,m.name_en,m.name_ko,m.year
            FROM article_models am JOIN models m ON m.id=am.model_id
            WHERE am.part_number=? ORDER BY m.year DESC,m.brand,m.name_en,m.model_code
        """, (row["part_number"],)).fetchall()
    return {"article": dict(row), "models": [dict(model) for model in models]}
