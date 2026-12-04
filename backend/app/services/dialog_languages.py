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
    "question": "en",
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


def text_language(body):
    from langdetect import DetectorFactory, detect_langs
    from langdetect.lang_detect_exception import LangDetectException

    words = re.findall(r"[^\W\d_]+", NON_WORD_REFERENCE.sub(" ", body or ""))
    if not words:
        return None
    sample = " ".join(words)[:2000]
    if sample.casefold() in COMMON_SINGLE_WORDS:
        return COMMON_SINGLE_WORDS[sample.casefold()]
    # Short requests about parts often look alike in Romance languages. Use
    # multiple independent language-specific words before overriding the detector.
    vocabulary = {
        "es": {
            "hola",
            "gracias",
            "necesito",
            "pieza",
            "piezas",
            "coche",
            "cuánto",
            "envío",
            "quisiera",
            "tienen",
            "pedido",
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
        },
        "en": {
            "hello",
            "thanks",
            "please",
            "need",
            "looking",
            "delivery",
            "order",
            "price",
            "shipping",
            "parts",
        },
    }
    words_present = set(sample.casefold().split())
    scores = sorted(
        ((len(words_present & hints), code) for code, hints in vocabulary.items()), reverse=True
    )
    if scores[0][0] >= 2 and scores[0][0] > scores[1][0]:
        return scores[0][1]
    DetectorFactory.seed = 0
    try:
        guesses = detect_langs(sample)
    except LangDetectException:
        return None
    return guesses[0].lang.lower() if guesses else None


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
