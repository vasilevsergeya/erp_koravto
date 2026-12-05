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


def accepts_list_edit(reference, edited):
    """Match edited T61 against the rendered lines, keeping values on their own row."""
    from difflib import SequenceMatcher

    if reference == edited:
        return True
    source = reference.splitlines()
    current = edited.splitlines()
    first_row = next((i for i, line in enumerate(source) if line.lstrip().startswith("•")), None)
    if first_row is None:
        return not changed(reference, edited)

    def contains_values(original, addition):
        actual = iter(values(addition))
        return all(any(item == expected for item in actual) for expected in values(original))

    # A moved row can appear as a deletion and insertion in a line diff.
    rows = [line for line in source if line.lstrip().startswith("•")]
    last = -1
    for line in current:
        if line.lstrip().startswith("•"):
            matched = [i for i, row in enumerate(rows) if contains_values(row, line)]
            if matched:
                if not any(i > last for i in matched):
                    return False
                last = next(i for i in matched if i > last)
    matcher = SequenceMatcher(None, source, current, autojunk=False)
    for action, start, end, new_start, new_end in matcher.get_opcodes():
        if action in ("insert", "equal"):
            continue
        if action == "delete":
            if start < first_row and any(values(line) for line in source[start:min(end, first_row)]):
                return False
            continue
        # Unchanged surrounding lines delimit the replacement. Match each edited
        # list row separately so another part with the same price cannot validate it.
        old = source[start:end]
        new = current[new_start:new_end]
        before = [line for line in old if line.lstrip().startswith("•")]
        after = [line for line in new if line.lstrip().startswith("•")]
        if before and after:
            last = -1
            for line in after:
                candidates = [i for i, prior in enumerate(before) if contains_values(prior, line)]
                if not candidates or not any(i > last for i in candidates):
                    return False
                last = next(i for i in candidates if i > last)
            old = [line for line in old if line not in before]
            new = [line for line in new if line not in after]
        elif before and not after:
            # A manager can replace a removed row with a new paragraph. A row
            # whose bullet alone disappeared still has its part number or text.
            remaining = " ".join(new)
            for prior in before:
                kept_identifier = any(value in remaining for _, value in values(prior))
                prior_words = re.findall(r"\w+", prior.casefold())
                current_words = re.findall(r"\w+", remaining.casefold())
                shared = SequenceMatcher(None, prior_words, current_words, autojunk=False).find_longest_match()
                if (kept_identifier or shared.size >= 2) and not contains_values(prior, remaining):
                    return False
            old = [line for line in old if line not in before]
        if not contains_values("\n".join(old), "\n".join(new)):
            return False
    return True
