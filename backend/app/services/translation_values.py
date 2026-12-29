"""Ordered identifiers, money, percentages and quantities that a translation must preserve."""

import hashlib
import hmac
import json
import re
from collections import Counter

from fastapi import HTTPException
from pydantic import BaseModel, Field

from app.core.config import config

TOKEN = re.compile(
    r"https?://[^\s<>]+|"
    r"(?<!\w)(?=[A-Za-z0-9._/-]*\d)(?=[A-Za-z0-9._/-]*[A-Za-z])[A-Za-z0-9]+(?:[._/-][A-Za-z0-9]+)*(?!\w)|"
    r"(?<!\w)[+#−-]?\d+(?:[.,:/‐‑–-]\d+)*(?:\s*%)?",
    re.I,
)
# A unit belongs to the adjacent number. Keep amounts in sequence so that two
# quoted prices cannot be swapped while allowing a date or order ID to move in a sentence.
UNITS = {
    "USD": r"USD|US\$|\$|dollars?(?: américains?)?|d[oó]lar(?:es)?|доллар(?:а|ов|ы|ах)?",
    "EUR": r"EUR|€|euros?|евро",
    "GBP": r"GBP|£|pounds?|livres?|libras?|фунт(?:а|ов|ы)?",
    "KRW": r"KRW|₩|wons?|вон(?:а|ов|ы)?",
    "RUB": r"RUB|₽|rubles?|roubles?|rublos?|руб(?:лей|ля|ль|ли|лём)?",
    "CAD": r"CAD|CA\$",
    "AUD": r"AUD|AU\$",
    "percent": r"%|per\s+cent|percent(?:age)?|pour\s+cent|por\s+ciento|процент(?:ов|а|ы)?",
    "digits": r"digits?|chiffres?|d[ií]gitos?|значн[а-яё]*|цифр[а-яё]*",
    "days": (r"(?:business\s+)?days?|jours?|d[ií]as?|(?:рабоч(?:их|ие|его|ий)\s+)?(?:день|дня|дней)|"
             r"дневн[а-яё]*|сут(?:ки|ок)|(?:من\s+)?أيام(?:\s+العمل)?|يوم(?:ين|ًا|اً)?"),
    "weeks": r"weeks?|semaines?|semanas?|недел(?:ь|и|я|ю)",
    "hours": r"hours?|heures?|horas?|час(?:ов|а|ы)?",
}
UNIT = re.compile(
    "|".join(f"(?P<{key}>{pattern})" for key, pattern in UNITS.items()) + r"(?![^\W\d_])", re.I
)
MONEY_CODES = {"USD", "EUR", "GBP", "KRW", "RUB", "CAD", "AUD"}
NUMBER = re.compile(r"[+#№−-]?\d+(?:[.,]\d+)?(?:\s*%)?")
ORDER_LABEL = re.compile(
    r"(?:order|commande|pedido|заказ[ау]?)\s*(?:no\.?|n[º°]|number|номер|№|#)?\s*$", re.I
)


HYPHENATED_UNIT = re.compile(
    r"(?<=\d)[‐‑–-](?=(?:" + "|".join(UNITS.values()) + r")(?![^\W\d_]))", re.I
)


NUMBER_FORMAT = re.compile(
    r"(?P<literal>https?://[^\s<>]+|(?<!\w)(?=[A-Za-z0-9._/-]*\d)(?=[A-Za-z0-9._/-]*[A-Za-z])[A-Za-z0-9]+(?:[._/-][A-Za-z0-9]+)*)"
    r"|(?P<range>(?<=\d)[‐‑‒–—−](?=\d))"
    r"|(?P<group>(?<![\w.,])(?:[1-9]\d{0,2})(?:,\d{3})+(?!\d|,\d)|(?<![\w.,])[1-9]\d{0,2}(?:[ \u00a0\u202f]\d{3})+(?!\d))"
)


def values(text):
    # Match grouping separators only between complete groups of three digits.
    # Preserve decimal precision, URLs and alphanumeric order/part identifiers.
    def normalize(match):
        if match.lastgroup == "literal":
            return match[0]
        if match.lastgroup == "range":
            return "-"
        return re.sub(r"[, \u00a0\u202f]", "", match[0])

    text = NUMBER_FORMAT.sub(normalize, text)
    text = HYPHENATED_UNIT.sub(" ", text)
    tokens = []
    matches = list(TOKEN.finditer(text))
    last_end = 0
    for match in matches:
        value = match[0]
        if value.lower().startswith(("http://", "https://")):
            tokens.append(("url", value.rstrip(".,;!?)")))
        elif NUMBER.fullmatch(value):
            left = text[last_end : match.start()].rstrip()
            right = text[match.end() :].lstrip()
            before = next((m for m in UNIT.finditer(left) if m.end() == len(left)), None)
            after = UNIT.match(right)
            if value.rstrip().endswith("%"):
                kind = "percent"
            elif value.startswith("#") or left.endswith("№") or ORDER_LABEL.search(left):
                kind = "order"
            elif before and before.lastgroup in MONEY_CODES:
                kind = before.lastgroup
            else:
                kind = after.lastgroup if after else "number"
            normalized = re.sub(r"[\s%#№]", "", value).replace(",", ".").replace("−", "-")
            tokens.append((kind, normalized))
        else:
            tokens.append(("identifier", value))
        last_end = match.end()
    return tokens


def changed(source, translated):
    return value_groups(values(source)) != value_groups(values(translated))


def value_groups(tokens):
    grouped = {}
    for kind, value in tokens:
        key = "money" if kind in MONEY_CODES else kind
        grouped.setdefault(key, []).append((kind, value))
    return grouped


def render_proof(user_id, conversation_id, code, version, canonical):
    from itsdangerous import URLSafeSerializer

    return URLSafeSerializer(config().secret_key, salt="reply-template-values-v1").dumps(
        [user_id, conversation_id, code, version, canonical]
    )


class InsertedTemplate(BaseModel):
    # The editor supplies Unicode code-point offsets for the current text.
    start: int = Field(ge=0, le=10000)
    end: int = Field(ge=0, le=10000)
    proof: str = Field("", max_length=40000)
    legacy_text: str = Field("", max_length=10000)


class EditCheck(BaseModel):
    template_proofs: list[str] = Field(default_factory=list, max_length=30)
    inserted_templates: list[InsertedTemplate] = Field(default_factory=list, max_length=30)
    value_confirmation: str = Field("", max_length=64)


def rendered_text(proof, user_id, conversation_id):
    from itsdangerous import BadData, URLSafeSerializer

    serializer = URLSafeSerializer(config().secret_key, salt="reply-template-values-v1")
    try:
        actor, conversation, _, _, canonical = serializer.loads(proof)
        if (actor, conversation) != (user_id, conversation_id):
            raise ValueError()
        return canonical
    except (BadData, TypeError, ValueError):
        raise HTTPException(422, "Снова выберите шаблон для этого диалога") from None


def value_label(token):
    kind, value = token
    if kind in MONEY_CODES:
        return f"{kind} {value}"
    unit = {"percent": "%", "days": "дн.", "weeks": "нед.", "hours": "ч.", "digits": "цифр"}.get(kind)
    return f"{value} {unit}" if unit else value


def confirm_edits(db, check, user_id, conversation_id, scope, body, reference=None, *,
                  chat=None, customer=None, translated=False):
    from app.services.ai_config import settings

    pairs = []
    remaining = []
    last = 0
    for item in check.inserted_templates:
        if not (last <= item.start <= item.end <= len(body)):
            raise HTTPException(422, "Обновите границы вставленного шаблона")
        source = rendered_text(item.proof, user_id, conversation_id) if item.proof else item.legacy_text
        pairs.append((source, body[item.start:item.end]))
        remaining.append(body[last:item.start])
        last = item.end
    remaining.append(body[last:])
    # Older saved composers have proofs but no editor ranges.
    references = [rendered_text(p, user_id, conversation_id) for p in check.template_proofs]
    if reference is not None:
        references.append(reference)
    if references:
        pairs.append(("\n".join(references), "\n".join(remaining)))
    from app.services.message_warnings import author_warnings

    cfg = settings(db)
    notices = author_warnings(body, chat, customer, translated, cfg) if chat is not None else []
    if not cfg.confirm_draft_value_changes:
        pairs = []
    removed, added = [], []
    for source, edited in pairs:
        before, after = Counter(values(source)), Counter(values(edited))
        removed.extend(map(value_label, (before - after).elements()))
        added.extend(map(value_label, (after - before).elements()))
    if not removed and not notices:
        return
    payload = json.dumps([user_id, conversation_id, scope, body, pairs, notices], ensure_ascii=False).encode()
    token = hmac.new(config().secret_key.encode(), payload, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(token.encode(), check.value_confirmation.encode()):
        raise HTTPException(409, {"code": "confirm_draft_values", "removed": removed,
                                  "added": added, "warnings": notices, "confirmation": token})
