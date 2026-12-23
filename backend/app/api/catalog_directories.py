"""Read-only lookups backed by the same SQLite snapshot as the parts catalog."""

import os
from contextlib import closing
from typing import Annotated, Literal

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response

from app.api import nomenclature
from app.api.auth import current_user
from app.services.storage import MAX_FILE_SIZE, s3_client

router = APIRouter(
    prefix="/api/nomenclature", tags=["nomenclature"], dependencies=[Depends(current_user)]
)
_MAX_ID = 2**63 - 1


def _type(code: str) -> str:
    return "SSYG" if code == "SSANGYONG" else code


@router.get("/types")
def catalog_types():
    with closing(nomenclature.connection()) as db:
        codes = {_type(row[0]) for row in db.execute("SELECT code FROM nomenclature_types")}
    return {"items": sorted(codes)}


def _has_media(db):
    # Catalogs built without an image import may not have this optional table yet.
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='article_media'"
    ).fetchone() is not None


@router.get("/media")
def catalog_media(
    q: Annotated[str, Query(max_length=100)] = "",
    kind: Literal["photo", "scheme"] | None = None,
    after: Annotated[int, Query(ge=0, le=_MAX_ID)] = 0,
    limit: Annotated[int, Query(ge=1, le=60)] = 24,
):
    # The cursor is the last returned media ID, including when a filter is active.
    sql = """
        SELECT id, part_number, nomenclature_type, kind, model_code, position
        FROM article_media WHERE id > ?
    """
    args: list[int | str] = [after]
    prefix = q.strip().upper()
    if prefix:
        sql += " AND part_number LIKE ? ESCAPE '!'"
        args.append(prefix.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%")
    if kind:
        sql += " AND kind = ?"
        args.append(kind)
    with closing(nomenclature.connection()) as db:
        if not _has_media(db):
            return {"items": [], "next": None}
        rows = db.execute(sql + " ORDER BY id LIMIT ?", [*args, limit + 1]).fetchall()
    items = [dict(row) for row in rows[:limit]]
    for item in items:
        item["nomenclature_type"] = _type(item["nomenclature_type"])
    return {"items": items, "next": items[-1]["id"] if len(rows) > limit else None}


_PHOTOS = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "bmp": "image/bmp"}


@router.get("/media/{media_id}/image")
def catalog_image(media_id: Annotated[int, Path(ge=1, le=_MAX_ID)]):
    # Where the parts card already supports signed downloads, share its access
    # checks, bucket and expiry. This also keeps large SVGs off the API server.
    download = getattr(nomenclature, "article_media", None)
    if download is not None:
        return download(media_id)

    # Same-origin delivery for installations without a direct download route.
    with closing(nomenclature.connection()) as db:
        if not _has_media(db):
            raise HTTPException(404)
        row = db.execute(
            "SELECT kind, object_key FROM article_media WHERE id = ?", (media_id,)
        ).fetchone()
    if not row:
        raise HTTPException(404)
    kind, key = row
    parts = key.split("/")
    ext = key.rsplit(".", 1)[-1].lower()
    mime = None
    if len(parts) >= 3 and not {"", ".", ".."}.intersection(parts) and "\\" not in key:
        if kind == "photo" and parts[1] == "photos":
            mime = _PHOTOS.get(ext)
        elif kind == "scheme" and parts[1] == "part-schemes" and ext == "svg":
            mime = "image/svg+xml"
    if not mime:
        raise HTTPException(404)
    bucket = os.getenv("CATALOG_MEDIA_BUCKET")
    if not bucket:
        raise HTTPException(503, "Хранилище изображений не настроено")
    try:
        with closing(s3_client().get_object(Bucket=bucket, Key=key)["Body"]) as body:
            data = body.read(MAX_FILE_SIZE + 1)
    except (BotoCoreError, ClientError, OSError):
        raise HTTPException(503, "Не удалось получить изображение") from None
    if not data or len(data) > MAX_FILE_SIZE:
        raise HTTPException(502, "Не удалось загрузить изображение")
    return Response(
        data,
        media_type=mime,
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'",
            "Cross-Origin-Resource-Policy": "same-origin",
            # Allow <img> rendering, but never open an SVG as an active document.
            "Content-Disposition": "attachment" if kind == "scheme" else "inline",
        },
    )
