import sqlite3
from contextlib import closing
from functools import lru_cache

import boto3
from botocore.config import Config as AWSConfig
from fastapi.responses import RedirectResponse
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.auth import current_user
from app.core.config import config
from app.core.db import get_db
from app.shop.inventory import states, stock_values

router = APIRouter(prefix="/api/nomenclature", tags=["nomenclature"], dependencies=[Depends(current_user)])
CATALOG = Path("/data/nomenclature/catalog.sqlite")


def canonical_type(code):
    # Old bookmarks, carts and pagination cursors may still carry the previous code.
    return "SSYG" if code == "SSANGYONG" else code


def stored_type(db, code):
    if canonical_type(code) != "SSYG":
        return code
    # Readers can run against either side of the atomic catalog migration.
    if db.execute("SELECT 1 FROM nomenclature_types WHERE code='SSYG'").fetchone():
        return "SSYG"
    return "SSANGYONG"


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
    for item in items:
        item["nomenclature_type"] = canonical_type(item["nomenclature_type"])
    stored = states(session, [(i["part_number"],i["nomenclature_type"]) for i in items])
    for i in items:
        saved = stored.get((i["part_number"], i["nomenclature_type"]))
        if i["nomenclature_type"] == "SSYG" and saved is None and i.get("stock_qty") is None:
            i.update(stock_mode="unknown", stock_available=None, stock_qty=None)
            continue
        stock = stock_values(i, saved)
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
    with closing(connection()) as db:
        db.execute("BEGIN")
        cursor, values = ("part_number > ?", (after,)) if after_type is None else (
            "(part_number, nomenclature_type) > (?, ?)", (after, stored_type(db, after_type))
        )
        rows = db.execute(f"""
            SELECT * FROM articles WHERE part_number LIKE ? ESCAPE '!' AND {cursor}
            ORDER BY part_number, nomenclature_type LIMIT ?
        """, (pattern, *values, limit + 1)).fetchall()
    last = rows[limit - 1] if len(rows) > limit else None
    return {"items": with_stock(session, rows[:limit]),
            "next": last["part_number"] if last else None,
            "next_type": canonical_type(last["nomenclature_type"]) if last else None}


def replacement_rows(db, number, kind, *, incoming):
    match, other = ("supply_number", "part_number") if incoming else ("part_number", "supply_number")
    rows = db.execute(f"""
        SELECT r.{other} AS number, m.model_code, m.name_en AS model_name,
               r.option_code, r.valid_from, r.valid_until, r.epc_group, r.position,
               EXISTS(SELECT 1 FROM articles a WHERE a.part_number=r.{other}
                      AND a.nomenclature_type=r.nomenclature_type) AS has_card
        FROM article_replacements r JOIN models m ON m.id=r.model_id
        WHERE r.nomenclature_type=? AND r.{match}=?
        ORDER BY r.{other},m.model_code,r.epc_group,r.position,r.valid_from,r.valid_until,r.option_code
    """, (kind, number))
    return [dict(row) for row in rows]


@lru_cache(maxsize=1)
def catalog_s3():
    return boto3.client("s3", region_name=config().s3_region,
                        config=AWSConfig(signature_version="s3v4", s3={"addressing_style": "virtual"}))


@router.get("/media/{media_id}")
def article_media(media_id: int):
    with closing(connection()) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='article_media'").fetchone():
            raise HTTPException(404)
        row = db.execute("SELECT object_key FROM article_media WHERE id=? AND nomenclature_type IN ('SSYG','SSANGYONG')",
                         (media_id,)).fetchone()
    if not row or not row[0].startswith(("KG_PHOTO_ SCHEME/photos/", "KG_PHOTO_ SCHEME/part-schemes/")):
        raise HTTPException(404)
    if not config().catalog_media_bucket:
        raise HTTPException(503, "Хранилище изображений не настроено")
    url = catalog_s3().generate_presigned_url("get_object",
            Params={"Bucket": config().catalog_media_bucket, "Key": row[0]}, ExpiresIn=600)
    return RedirectResponse(url, headers={"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"})


@router.get("/article")
def article(number: str = Query(min_length=1, max_length=100),
            nomenclature_type: str | None = Query(None, max_length=100), session=Depends(get_db)):
    with closing(connection()) as db:
        db.execute("BEGIN")
        if nomenclature_type is None:
            row = db.execute("""
                SELECT * FROM articles WHERE part_number=?
                ORDER BY (nomenclature_type='MOBS') DESC, nomenclature_type LIMIT 1
            """, (number.strip(),)).fetchone()
        else:
            row = db.execute("SELECT * FROM articles WHERE part_number=? AND nomenclature_type=?",
                             (number.strip(), stored_type(db, nomenclature_type))).fetchone()
        if row is None:
            raise HTTPException(404, "Артикул не найден")
        models = db.execute("""
            SELECT m.brand,m.model_code,m.name_en,m.name_ko,m.year
            FROM article_models am JOIN models m ON m.id=am.model_id
            WHERE am.part_number=? AND am.nomenclature_type=?
            ORDER BY m.year DESC,m.brand,m.name_en,m.model_code
        """, (row["part_number"],row["nomenclature_type"])).fetchall()
        extra = {}
        if row["nomenclature_type"] in ("BGWR", "BSCH", "DLPH", "DNSO", "GMKR", "GMPK", "GRRT", "HHYD", "HNKG",
                                        "KOBO", "KYNG", "NOBX", "OEM", "RBLD", "STRB", "TLKR", "UNCN", "USED", "DWON", "HNON", "SSYG"):
            numbers = db.execute("""
                SELECT compatible_number FROM article_compatible_numbers
                WHERE part_number=? AND nomenclature_type=?
                ORDER BY compatible_number
            """, (row["part_number"], row["nomenclature_type"]))
            compatible_numbers = [item["compatible_number"] for item in numbers]
            if compatible_numbers or row["nomenclature_type"] != "SSYG":
                extra["compatible_numbers"] = compatible_numbers
        if canonical_type(row["nomenclature_type"]) == "SSYG":
            key = row["part_number"]
            extra["replacements"] = replacement_rows(db, key, row["nomenclature_type"], incoming=False)
            extra["replaces"] = replacement_rows(db, key, row["nomenclature_type"], incoming=True)
            extra["media"] = [dict(r) for r in db.execute("""
                SELECT id,kind,model_code,position FROM article_media
                WHERE part_number=? AND nomenclature_type=? ORDER BY kind,model_code,position,id
            """, (key,row["nomenclature_type"]))]
    return {"article": with_stock(session, [row])[0], "models": [dict(model) for model in models], **extra}
