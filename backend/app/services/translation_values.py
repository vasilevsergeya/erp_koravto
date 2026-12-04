"""Ordered identifiers, money, percentages and quantities that a translation must preserve."""

import re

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
    "days": r"days?|jours?|d[ií]as?|день|дня|дней|дневн[а-яё]*|сут(?:ки|ок)",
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
            if value_groups(pending[start : start + len(required)]) == value_groups(required):
                pending = pending[start + len(required) :]
                break
        else:
            raise HTTPException(
                422, {"code": "template_values", "source": canonical, "translation": body}
            )
