"""Language choices shared by the editor, AI and cached timeline translations."""

import re
from typing import Annotated

from fastapi import HTTPException
from pydantic import Field

Language = Annotated[str, Field(pattern=r"^[a-z]{2,3}(?:-[A-Za-z]{2,4})?$")]


def manager_language(user):
    return getattr(user, "manager_language", None) or "en"


def client_language(customer, fallback=""):
    if not customer:
        return fallback or "en"
    manual = customer.translation_client_language
    return (customer.language or fallback or "en") if manual in ("", "auto") else manual


# Catalog references and contact details carry no linguistic evidence.
NON_WORD_REFERENCE = re.compile(
    r"(?:https?://|www\.)\S+|\S+@\S+|(?<!\w)(?=[\w./-]*\d)[\w./-]+|\b[A-HJ-NPR-Z]{17}\b",
    re.I,
)
COMMON_SINGLE_WORDS = {
    "bonjour": "fr",
    "merci": "fr",
    "salut": "fr",
    "hola": "es",
    "gracias": "es",
    "hello": "en",
    "hi": "en",
    "thanks": "en",
    "thank": "en",
    "reply": "en",
    "здравствуйте": "ru",
    "مرحبا": "ar",
    "price": "en",
    "shipping": "en",
    "yes": "en",
    "okay": "en",
    "precio": "es",
    "pedido": "es",
    "oui": "fr",
    "prix": "fr",
    "frage": "de",
    "preis": "de",
    "hallo": "de",
    "danke": "de",
    "привет": "ru",
    "спасибо": "ru",
}


# Use only the languages offered by the customer card. The detector still scores
# unsupported languages so that an unsupported winner can be rejected.
SUPPORTED_LANGUAGES = frozenset(
    "ru en ko de fr es it pt ar zh ja tr pl uk he id vi th hi nl".split()
)
VEHICLE_WORDS = frozenset(
    "kia hyundai renault mobis sportage tucson sonata elantra rio ceed accent santa fe arkana duster sorento crdi gdi awd sedan suv".split()
)
SHORT_TEXT_HINTS = {
    "en": {
        "hello",
        "thanks",
        "please",
        "much",
        "shipping",
        "price",
        "need",
        "available",
        "have",
        "delivery",
        "engine",
        "brake",
        "mirror",
        "left",
        "parts",
        "stock",
        "cost",
    },
    "es": {
        "hola",
        "gracias",
        "necesito",
        "pieza",
        "piezas",
        "coche",
        "cuánto",
        "cuanto",
        "envío",
        "quisiera",
        "tienen",
        "quiero",
        "dos",
        "pueden",
        "necesita",
        "para",
        "este",
        "pedido",
        "cuesta",
        "filtro",
        "aceite",
    },
    "fr": {
        "bonjour",
        "merci",
        "cherche",
        "pièce",
        "pièces",
        "voiture",
        "combien",
        "envoi",
        "voudrais",
        "avez",
        "commande",
        "livraison",
        "frein",
        "plaquettes",
    },
    "de": {
        "hallo",
        "danke",
        "brauche",
        "ersatzteil",
        "suche",
        "möchte",
        "kostet",
        "bestellung",
        "der",
        "beträgt",
        "preis",
        "versand",
        "bitte",
        "lieferung",
    },
    "ru": {
        "здравствуйте",
        "мне",
        "нужна",
        "нужно",
        "можете",
        "пожалуйста",
        "сколько",
        "стоит",
        "деталь",
        "доставка",
        "фильтр",
        "масла",
        "нужен",
        "заказ",
        "цена",
    },
    "ar": {"مرحبا", "السعر", "كم", "القطعة", "الشحن", "فلتر", "زيت"},
}
TRANSLITERATED_RUSSIAN = {
    "skolko",
    "stoit",
    "dostavka",
    "zdravstvuyte",
    "zapchast",
    "nuzhna",
    "mashiny",
    "detali",
    "otpravka",
    "pozhaluysta",
}


def text_language(body):
    from langdetect import DetectorFactory, detect_langs
    from langdetect.lang_detect_exception import LangDetectException

    clean = NON_WORD_REFERENCE.sub(" ", (body or "")[:4000]).casefold()
    words = [w for w in re.findall(r"[^\W\d_]+", clean) if w not in VEHICLE_WORDS]
    if not words:
        return None
    if len(words) == 1 and (
        len(words[0]) < 20 or not re.search(r"[\u3040-\u9fff\u0e00-\u0e7f]", words[0])
    ):
        return COMMON_SINGLE_WORDS.get(words[0])
    unique = set(words)
    if len(unique & TRANSLITERATED_RUSSIAN) >= 3:
        return "ru"
    scores = sorted(
        ((len(unique & hints), code) for code, hints in SHORT_TEXT_HINTS.items()), reverse=True
    )
    if scores[0][0] >= 2 and scores[0][0] > scores[1][0]:
        return scores[0][1]
    if sum(map(len, words)) < 20:
        return None
    sample = " ".join(words)
    # Model/part descriptions in Latin script are highly ambiguous without prose.
    if len(words) < 4 and sample.isascii():
        return None
    DetectorFactory.seed = 0
    try:
        guesses = detect_langs(sample)
    except LangDetectException:
        return None
    if not guesses or guesses[0].prob < 0.85:
        return None
    lang = guesses[0].lang.split("-")[0]
    return lang if lang in SUPPORTED_LANGUAGES else None


def remember_first_language(db, conversation, message):
    """Claim the first live text in the same transaction as the inbound message."""
    from sqlalchemy import update
    from app.models import Customer, now

    if (
        not conversation.customer_id
        or message.deleted
        or message.is_private_note
        or message.kind in ("geo", "vcard")
    ):
        return
    customer = db.get(Customer, conversation.customer_id)
    if not customer or customer.language_origin != "default":
        return
    code = text_language(message.body)
    if code:
        db.execute(
            update(Customer)
            .where(Customer.id == customer.id, Customer.language_origin == "default")
            .values(
                language=code,
                language_origin="detected",
                version=Customer.version + 1,
                updated_at=now(),
            )
        )


def source_for_send(body, declared, target, choice):
    if choice == "client":
        detected = text_language(body)
        if detected == target or (declared == target and detected and len(body.split()) > 1):
            return detected
    return declared


def incoming_enabled(customer, language):
    if not customer:
        return False
    if customer.incoming_translation_auto:
        return bool(client_language(customer) and client_language(customer) != language)
    return customer.translate_incoming


def outgoing_language(customer, language, requested=None):
    if requested == "client":
        return client_language(customer)
    if requested == "original":
        return language
    if requested:
        return requested
    if customer and customer.translate_outgoing:
        target = client_language(customer)
        if not target:
            raise HTTPException(409, "Язык клиента ещё не определён. Выберите язык отправки.")
        return target
    return language


def neutral_greeting(text, customer_name, declared_name=""):
    """Drop an unverified name in a greeting; never borrow names from history/examples."""
    allowed = re.sub(r"\s+", " ", customer_name or "").strip().casefold()
    candidate = declared_name.strip()
    match = re.match(
        r"^\s*(?:hello|hi|dear|hola|bonjour|здравствуйте|привет|уважаемый|مرحب[اًا]*|أهلا)\s*[,،]?\s+([^\n!！,،:;?]{1,60})[!！,،:]",
        text,
        re.I,
    )
    if not candidate and match:
        found = match.group(1).strip()
        if len(found.split()) <= 3 and (
            found[:1].isupper() or re.search(r"[\u0600-\u06ff]", found)
        ):
            candidate = found
    valid = bool(candidate and allowed and candidate.casefold() in (allowed, allowed.split()[0]))
    generic = {"customer", "client", "sir", "madam", "клиент", "друг", "amigo", "cliente"}
    if candidate.casefold() in generic:
        return text, False
    if candidate and not valid and candidate in text[:100]:
        # Keep the rest of the answer unchanged. Name removal is literal, never a regex from input.
        text = text.replace(candidate, "", 1)
        text = re.sub(r"[ \t]+([!！,،:])", r"\1", text)
        text = re.sub(r"^([^\n]{1,30}?)[ \t]*[,،][ \t]*[,،]", r"\1,", text)
        return text, True
    return text, False
