"""Language choices shared by the editor, AI and cached timeline translations."""

import re
from typing import Annotated

from fastapi import HTTPException
from pydantic import Field

from app.services.reply_text import site_text
from app.services.wazzup_stub import PREFIX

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
    "thanks": "en",
    "thank": "en",
    "reply": "en",
    "здравствуйте": "ru",
    "مرحبا": "ar",
    "price": "en",
    "shipping": "en",
    "yes": "en",
    "precio": "es",
    "oui": "fr",
    "prix": "fr",
    "frage": "de",
    "preis": "de",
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
# Match complete expressions. Individual catalog words such as "filtro" and
# greetings such as "hallo" occur in several of the supported languages.
SHORT_TEXT_HINTS = {
    "en": ("how much", "do you have", "shipping cost", "i need"),
    "es": ("cuánto cuesta", "cuanto cuesta", "filtro de aceite", "para mi coche", "me pueden", "quiero comprar"),
    "fr": ("avez vous", "je cherche", "je voudrais", "quel est le prix", "plaquettes de frein"),
    "de": ("was kostet", "haben sie", "auf lager", "preis bitte", "preis beträgt", "ich brauche", "können sie"),
    "ru": ("сколько стоит", "есть ли", "в наличии", "фильтр масла", "мне нужна", "вы сможете"),
    "ar": ("كم السعر", "فلتر زيت", "كم تكلفة", "هل يمكنني", "هل هذه"),
    "nl": ("wat kost", "ik wil graag", "heeft u", "op voorraad"),
    "pt": ("bom dia", "boa tarde", "quanto custa", "preciso de dois", "filtro de óleo"),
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
    if (body or "").startswith(PREFIX):
        return None
    from langdetect import DetectorFactory, detect_langs
    from langdetect.lang_detect_exception import LangDetectException

    clean = NON_WORD_REFERENCE.sub(" ", site_text(body or "")[1][:4000]).casefold()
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
    sample = " ".join(words)
    padded = f" {sample} "
    matches = [
        code for code, phrases in SHORT_TEXT_HINTS.items()
        if any(f" {phrase} " in padded for phrase in phrases)
    ]
    if matches:
        return matches[0] if len(matches) == 1 else None
    if sum(map(len, words)) < 20:
        return None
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


def profile_language(body):
    if not body or body.startswith(PREFIX):
        return None
    clean = NON_WORD_REFERENCE.sub(" ", site_text(body)[1])
    if sum(c.isalpha() for c in clean) < 15:
        return None
    return text_language(clean)


def remember_first_language(db, conversation, message):
    """First suitable text, then two consecutive confident texts in another language."""
    from sqlalchemy import select

    from app.models import Conversation, Customer, Message, now

    if (not conversation.customer_id or message.deleted or message.is_private_note
            or message.kind in ("geo", "vcard") or not message.body):
        return
    code = profile_language(message.body)
    if not code:
        return
    customer = db.scalar(select(Customer).where(Customer.id == conversation.customer_id)
                         .with_for_update().execution_options(populate_existing=True))
    if not customer or customer.translation_client_language not in ("auto", ""):
        return
    if customer.language_origin != "default":
        if customer.language == code:
            return
        recent = db.execute(select(Message.id, Message.body).join(Conversation)
            .where(Conversation.customer_id == customer.id, Message.direction == "in",
                   ~Message.deleted, ~Message.is_private_note, Message.body != "", ~Message.body.startswith(PREFIX),
                   ~Message.kind.in_(["geo","vcard"]))
            .order_by(Message.timeline_at.desc(),Message.created_at.desc(),Message.id.desc())
            .limit(2)).all()
        if len(recent) != 2 or recent[0].id != message.id or profile_language(recent[1].body) != code:
            return
    customer.language = code
    customer.language_origin = "detected"
    customer.version += 1
    customer.updated_at = now()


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
