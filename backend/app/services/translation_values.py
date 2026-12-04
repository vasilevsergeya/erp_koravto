"""Ordered identifiers, money, percentages and quantities that a translation must preserve."""

import re

TOKEN = re.compile(
    r"https?://[^\s<>]+|"
    r"(?<!\w)(?=[A-Za-z0-9._/-]*\d)(?=[A-Za-z0-9._/-]*[A-Za-z])[A-Za-z0-9]+(?:[._/-][A-Za-z0-9]+)*(?!\w)|"
    r"(?<!\w)[+#−-]?\d+(?:[.,:/‐‑–-]\d+)*(?:\s*%)?",
    re.I,
)
MONEY = re.compile(r"(?<!\w)(USD|EUR|KRW|RUB|GBP|CAD|AUD)(?!\w)|[$€₩₽£]", re.I)
CURRENCIES = {"$": "USD", "€": "EUR", "₩": "KRW", "₽": "RUB", "£": "GBP"}


def values(text):
    tokens = []
    for match in TOKEN.finditer(text):
        value = match[0]
        if value.lower().startswith(("http://", "https://")):
            tokens.append(("url", value.rstrip(".,;!?)")))
        elif re.fullmatch(r"[+#−-]?\d+(?:[.,]\d+)?(?:\s*%)?", value):
            value = value.replace(",", ".").replace(" ", "").replace("−", "-")
            left = text[: match.start()].rstrip()
            right = text[match.end() :].lstrip()
            currency = next(
                (m[0] for m in MONEY.finditer(left[-4:]) if m.end() == len(left[-4:])), None
            )
            after = MONEY.match(right)
            if not currency and after:
                currency = after[0]
            key = CURRENCIES.get(currency, currency.upper() if currency else "number")
            tokens.append((key, value))
        else:
            tokens.append(("identifier", value))
    return tokens


def changed(source, translated):
    return values(source) != values(translated)


def render_proof(user_id, conversation_id, code, version, canonical):
    from itsdangerous import URLSafeSerializer

    from app.core.config import config

    return URLSafeSerializer(config().secret_key, salt="reply-template-values-v1").dumps(
        [user_id, conversation_id, code, version, canonical]
    )


def check_render_proofs(proofs, user_id, conversation_id, body):
    from fastapi import HTTPException
    from itsdangerous import BadData, URLSafeSerializer

    from app.core.config import config

    pending = values(body)
    serializer = URLSafeSerializer(config().secret_key, salt="reply-template-values-v1")
    for proof in proofs:
        try:
            actor, conversation, _, _, canonical = serializer.loads(proof)
            if (actor, conversation) != (user_id, conversation_id):
                raise ValueError()
        except (BadData, TypeError, ValueError):
            raise HTTPException(422, "Снова выберите шаблон для этого диалога") from None
        required = values(canonical)
        if not required:
            continue
        for start in range(len(pending) - len(required) + 1):
            if pending[start : start + len(required)] == required:
                pending = pending[start + len(required) :]
                break
        else:
            raise HTTPException(
                422, {"code": "translation_values", "source": canonical, "translation": body}
            )
