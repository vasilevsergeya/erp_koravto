"""Recognize payment notices locally. Never retain or send OCR text to the model."""

import asyncio
import io
import re
import subprocess

from PIL import Image

from app.core.db import SessionLocal
from app.models import Attachment
from app.services.storage import MAX_FILE_SIZE, read_file

SUCCESS = re.compile(
    r"payment (?:successful|sent|completed|made)|transaction successful|money sent|you(?:'ve| have) sent|"
    r"оплата (?:прошла|выполнена|успешна)|перевод выполнен|плат[её]ж выполнен|"
    r"pago (?:realizado|enviado|completado)|paiement (?:envoyé|effectué)|pagamento (?:efetuado|concluído)|"
    r"zahlung (?:gesendet|erfolgreich)|pagamento effettuato|결제 완료|支付成功|تم الدفع|"
    r"pembayaran berhasil|ödeme başarılı|płatność zrealizowana",
    re.I,
)


def proof(data):
    with Image.open(io.BytesIO(data), formats=["PNG", "JPEG", "WEBP"]) as img:
        if img.width * img.height > 8_000_000:
            return False
        img.thumbnail((1200, 1600))
        buffer = io.BytesIO()
        img.convert("L").save(buffer, "PNG")
    for languages in ("eng+rus+spa+fra+por+deu+ita", "kor+chi_sim+ara+ind+tur+pol"):
        result = subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", languages],
            input=buffer.getvalue(),
            timeout=6,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            env={"PATH": "/usr/bin:/bin", "OMP_THREAD_LIMIT": "1"},
        )
        if SUCCESS.search(" ".join(result.stdout.decode().split())):
            return True
    return False


def check(attachment_id):
    with SessionLocal() as db:
        row = db.get(Attachment, attachment_id)
        if not row or row.size > MAX_FILE_SIZE:
            return False
        key, backend = row.storage_key, row.backend
    return proof(read_file(key, backend))


async def payment_image(ids):
    for attachment_id in ids[-3:]:
        try:
            if await asyncio.to_thread(check, attachment_id):
                return True
        except Exception:
            # Unknown or inaccessible images retain the ordinary photo workflow.
            continue
    return False
