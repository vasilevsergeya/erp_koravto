"""Language-neutral guards for sales reply rendering."""

import re

GREETINGS = {
    "en": "Hello!",
    "ru": "Здравствуйте!",
    "es": "¡Hola!",
    "ar": "مرحبًا!",
    "fr": "Bonjour !",
    "pt": "Olá!",
    "de": "Hallo!",
    "it": "Buongiorno!",
    "tr": "Merhaba!",
    "pl": "Dzień dobry!",
    "zh": "您好！",
    "ko": "안녕하세요!",
    "id": "Halo!",
}
GREETING = re.compile(
    r"^[\s¡]*(?:hello|hi|hey|dear|good (?:morning|afternoon|evening|day)|здравствуйте|привет|"
    r"добры[йе] (?:день|вечер)|доброе утро|hola|buen(?:os días|as tardes|as noches)|"
    r"مرحب[ً]?ا[ً]?|أهلا|السلام عليكم|bonjour|salut|bonsoir|olá|ola|bom dia|boa (?:tarde|noite)|"
    r"hallo|guten (?:tag|morgen|abend)|ciao|buongiorno|buonasera|merhaba|selam|dzień dobry|"
    r"您好|你好|안녕하세요|안녕하십니까|halo|selamat (?:pagi|siang|sore|malam)|こんにちは|"
    r"goedendag|добрий день|вітаю|שלום|xin chào|สวัสดี|नमस्ते|hej|salaam)(?!\w)",
    re.I,
)
LIST_ITEM = re.compile(r"^(?:[•*-]|\d+[.)])\s*")
# Check immediately after a bare number, both in feature extraction (4–6 digits)
# and in the fallback parser for other order reference formats.
QUANTITY_OR_DATE = re.compile(
    r"[ \t]*(?:[./]\d{1,2}\b|(?:days?|weeks?|months?|hours?|ago|items?|pcs?|parts?"
    r"|день|дн\w*|недел\w*|месяц\w*|час\w*|шт|штук\w*"
    r"|d[ií]as?|semanas?|mes(?:es)?|horas?|piezas?|jours?|semaines?|mois|heures?|pi[eè]ces?"
    r"|january|february|march|april|may|june|july|august|september|october|november|december"
    r"|январ[ья]|феврал[ья]|марта?|апрел[ья]|ма[йя]|июн[ья]|июл[ья]|августа?|(?:сентя|октя|ноя|дека)бр[ья]"
    r"|(?:de )?(?:enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|octubre|noviembre|diciembre)"
    r"|janvier|f[ée]vrier|mars|avril|mai|juin|juillet|ao[uû]t|septembre|octobre|novembre|d[ée]cembre)\b)",
    re.I,
)
# Keep the customer's words separate from labels used to type identifiers.
# Spaces in labels must never consume the next field on a new line.
SITE_INTRO = re.compile(
    r"^\s*hello\s+koravto\s*,\s*i\s+have\s+a\s+question\b"
    r"(?P<used>\s+regarding\s+used\s+parts\s+from\s+korea\b)?[ \t]*[.]?",
    re.I,
)
FORM_FIELDS = re.compile(
    r"^[ \t]*(?:(?P<order>order)|part)[ \t]*(?:number\b|no\b\.?|#)"
    r"(?P<label>[ \t]*(?:\([ \t]*if[ \t]+applicable[ \t]*\)|/[ \t]*vin\b)?)"
    r"[ \t]*(?:[:：]|(?=[(#№]))[ \t]*(?P<value>.*)$",
    re.I,
)
CONTACT_FORM = re.compile(r"new message .*contact form|contact form submission", re.I)


def site_text(body):
    """Return site kind, customer text and text with machine-readable field labels."""
    intro = SITE_INTRO.match(body)
    lines = (body[intro.end():] if intro else body).splitlines()
    fields = [FORM_FIELDS.match(line) for line in lines]
    labels = [field for field in fields if field]
    if not (intro or len(labels) >= 2 or any(m["label"].strip() for m in labels)
            or CONTACT_FORM.search(body)):
        return "", body, body
    words, references = [], []
    for line, field in zip(lines, fields, strict=True):
        if not field:
            if re.fullmatch(r"\s*(?:message|comment|vin|name|email|phone|country code|body)\s*[:：]\s*", line, re.I):
                continue
            words.append(line)
            references.append(line)
            continue
        value = field["value"].strip()
        # Clients also put the value inside parentheses in place of the hint.
        value = re.sub(r"^\(([^()]*)\)\s*[:：]?\s*", r"\1 ", value).strip()
        if field["order"]:
            value = re.sub(r"^(?:nr\.?|no\.?|[#№])\s*(?=\d)", "", value, flags=re.I)
        if value:
            words.append(value)
            references.append(("order number " if field["order"] else "P/N ") + value)
    kind = "used" if intro and intro["used"] else "inquiry"
    return kind, "\n".join(words).strip(), "\n".join(references).strip()


def site_form(body):
    return bool(site_text(body)[0])


def empty_form(body):
    kind, words, _ = site_text(body)
    return bool(kind and not words.strip(" \t\r\n—-:|"))


def salute(language, name=""):
    code = language.split("-")[0].lower()
    if name and code == "en":
        return f"Hello {name}!"
    return GREETINGS.get(code, "Hello!")


def strip_greetings(text):
    text = text.strip()
    original = text
    while match := GREETING.match(text):
        tail = text[match.end() :]
        # An optional addressee belongs to the salutation. Avoid swallowing a sentence.
        address = re.match(
            r"(?:[,，،][ \t]+(?=[\w'-]{1,40}[!！])|[ \t]+)[\w'-]{1,40}(?:[ \t]+[\w'-]{1,40}){0,2}[ \t]*(?=[!,，！.،:\n]|$)",
            tail,
        )
        if address and not re.search(
            r"\b(?:thank|please|we|i|your|you|gracias|merci)\b", address[0], re.I
        ):
            tail = tail[address.end() :]
        text = tail.lstrip("!！.,，،: \t\r\n")
    if text != original:
        text = text[:1].upper() + text[1:]
    return text


def paragraphs(values):
    if not isinstance(values, list) or not values or not all(isinstance(v, str) for v in values):
        raise ValueError("invalid_paragraphs")
    out: list[str] = []
    for value in values:
        lines = [line.strip() for line in strip_greetings(value).splitlines() if line.strip()]
        for i, line in enumerate(lines):
            if (
                i
                and LIST_ITEM.match(line)
                and (LIST_ITEM.match(lines[i - 1]) or lines[i - 1].endswith(":"))
            ):
                out[-1] += "\n" + line
            else:
                out.append(line)
    return "\n\n".join(out)
