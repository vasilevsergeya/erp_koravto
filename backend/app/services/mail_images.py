"""Private content-addressed image archive shared by the API and Gmail worker."""
import base64
import hashlib
import mimetypes
import quopri
import sqlite3
import tempfile
import threading
from collections import defaultdict, deque
from contextlib import closing
from io import BytesIO
from pathlib import Path

from fastapi import HTTPException, Response
from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener

register_heif_opener()

from app.integrations.gmail_imap import text_parts

ROOT = Path("/data/files/gmail-images-v1")
IMAGE_EXT = set(".jpg .jpeg .jfif .png .gif .webp .bmp .tif .tiff .heic .heif .avif .svg .ico .jpe".split())
_preview_lock = threading.Lock()


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
            tmp = Path(out.name)
            out.write(data)
        tmp.replace(path)
    finally:
        if 'tmp' in locals():
            tmp.unlink(missing_ok=True)


def thumbnail(source, size):
    size = 160 if size <= 160 else 320 if size <= 320 else 640
    digest = source.name if isinstance(source, Path) else hashlib.sha256(source).hexdigest()
    dest = ROOT / "previews" / digest[:2] / f"{digest}-{size}.webp"
    with _preview_lock:
        if not dest.is_file():
            try:
                with Image.open(source if isinstance(source, Path) else BytesIO(source)) as im:
                    if im.width * im.height > 64_000_000:
                        raise ValueError("image too large for thumbnail")
                    im.draft("RGB", (size, size))
                    im.thumbnail((size, size), Image.Resampling.LANCZOS)
                    preview = ImageOps.exif_transpose(im).convert("RGBA")
                    out = BytesIO()
                    preview.save(out, format="WEBP", quality=78)
                atomic_write(dest, out.getvalue())
            except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
                raise HTTPException(422, "Не удалось создать миниатюру") from None
    return Response(dest.read_bytes(), media_type="image/webp", headers={
        "Cache-Control":"private, no-store", "X-Content-Type-Options":"nosniff"})


def leaves(node, prefix=""):
    if isinstance(node[0], list):
        for i, child in enumerate(node[0], 1):
            yield from leaves(child, f"{prefix}.{i}" if prefix else str(i))
    else:
        yield prefix or "1", node


def imap_images(client, info, mailbox, ident, names):
    ids = client.search(["X-GM-MSGID", str(int(ident, 16))])
    if not ids:
        return None
    uid = ids[0]
    tree = client.fetch([uid], ["BODYSTRUCTURE"])[uid][b"BODYSTRUCTURE"]
    indices = indices_by_name(names)
    result = []
    for section, part in leaves(tree):
        labels = []
        text_parts(part, labels)
        name = labels[0] if labels else ""
        index = indices[name].popleft() if indices[name] else None
        mime = b"/".join(part[:2]).decode("ascii", "replace").lower()
        if mime.startswith("image/") or (index is not None and Path(name).suffix.lower() in IMAGE_EXT):
            value = client.fetch([uid], [f"BODY.PEEK[{section}]"])[uid][f"BODY[{section}]".encode()]
            if part[5].upper() == b"BASE64":
                value = base64.b64decode(b"".join(value.split()), validate=True)
            elif part[5].upper() == b"QUOTED-PRINTABLE":
                value = quopri.decodestring(value)
            result.append((section, index, name, mime, value))
    return result


def indices_by_name(names):
    result = defaultdict(deque)
    for i, name in enumerate(names):
        result[name].append(i)
    return result


def api_parts(node, section=""):
    children = node.get("parts") or []
    if not children:
        yield section or "1", node
    for i, child in enumerate(children, 1):
        yield from api_parts(child, f"{section}.{i}" if section else str(i))


async def api_images(gmail, ident, names):
    item = await gmail.get("/messages/"+ident, {"format":"full"})
    indices = indices_by_name(names)
    result = []
    for section, part in api_parts(item["payload"]):
        name = part.get("filename") or ""
        mime = part.get("mimeType", "").lower()
        index = indices[name].popleft() if indices[name] else None
        if not (mime.startswith("image/") or (index is not None and Path(name).suffix.lower() in IMAGE_EXT)):
            continue
        body = part.get("body") or {}
        if body.get("attachmentId"):
            body = await gmail.get(f"/messages/{ident}/attachments/{body['attachmentId']}")
        result.append((section, index, name, mime, base64.urlsafe_b64decode(body.get("data", "")+"===")))
    return result


def save_images(channel, ident, images):
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    records = []
    descriptors = []
    for section, index, name, mime, content in images:
        digest = hashlib.sha256(content).hexdigest()
        dest = ROOT / "objects" / digest[:2] / digest
        if not dest.exists():
            atomic_write(dest, content)
        records.append((channel, ident, section, index, name, mime, digest, len(content)))
        descriptors.append((section, index, name, mime))
    with closing(sqlite3.connect(ROOT/"index.sqlite3", timeout=5)) as conn, conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS image (
            channel TEXT NOT NULL, provider_id TEXT NOT NULL, section TEXT NOT NULL, file_index INTEGER,
            name TEXT, mime TEXT NOT NULL, sha256 TEXT NOT NULL, bytes INTEGER NOT NULL,
            PRIMARY KEY(channel,provider_id,section), UNIQUE(channel,provider_id,file_index))""")
        conn.executemany("INSERT OR REPLACE INTO image VALUES(?,?,?,?,?,?,?,?)", records)
    return descriptors


def image_metadata(meta, descriptors):
    names = list(meta.get("attachments") or [])
    sections = dict(meta.get("archived_inline_sections") or {})
    types = dict(meta.get("image_mime_types") or {})
    by_section = {v: int(k) for k, v in sections.items()}
    for section, index, name, mime in descriptors:
        if index is None:
            index = by_section.get(section)
            if index is None:
                index = len(names)
                by_section[section] = index
                sections[str(index)] = section
                ext = mimetypes.guess_extension(mime, strict=False) or ".bin"
                names.append(name or f"Изображение {section}{ext}")
        elif index >= len(names) or names[index] != name:
            continue
        if not mime.startswith("image/"):
            mime = mimetypes.guess_type(names[index])[0] or mime
        types[str(index)] = "image/jpeg" if mime == "image/jpg" else mime
    return {**meta, "attachments":names, "archived_inline_sections":sections, "image_mime_types":types}
