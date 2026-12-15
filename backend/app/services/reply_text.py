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
FORM_FIELDS = re.compile(r"(?:order|part)\s*(?:number|no\.?|#)\s*[:：]", re.I)


def site_form(body):
    return len(FORM_FIELDS.findall(body)) >= 2 or bool(
        re.search(
            r"(?:new message .*contact form|contact form submission|(?:order|part) number\s*[:：].*\n.*(?:order|part) number\s*[:：])",
            body,
            re.I,
        )
    )


def empty_form(body):
    if not site_form(body):
        return False
    rest = FORM_FIELDS.sub(" ", body)
    rest = re.sub(
        r"(?im)^(?:message|comment|vin|name|email|phone|country code|body)\s*[:：]\s*$", "", rest
    )
    return not rest.strip(" \t\r\n—-:|")


def salute(language, name=""):
    code = language.split("-")[0].lower()
    if name and code == "en":
        return f"Hello {name}!"
    return GREETINGS.get(code, "Hello!")


def strip_greetings(text):
    text = text.strip()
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
    return text


def paragraphs(values):
    if not isinstance(values, list) or not values or not all(isinstance(v, str) for v in values):
        raise ValueError("invalid_paragraphs")
    out = []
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
