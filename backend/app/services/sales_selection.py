"""Follow-up decisions and product restrictions. The model never supplies a price or SKU."""

import asyncio
import re
from decimal import Decimal

from fastapi import HTTPException

from app.integrations.onec import OneCError
from app.services import order_status
from app.services.market_rules import BULK
from app.services.supplier_facts import recognized_number

SIGNALS = [
    "decline", "high_price", "thanks", "buy_offer", "payment_method", "new_photo",
    "used", "other_make", "korean_equipment", "renault_korea", "airbag",
    "airbag_component", "named_part_price",
]
GUIDANCE = """
For sales_signals, use these meanings in EVERY language. Classify just the current block.
decline: explicitly no longer wants the quoted item, bought elsewhere or will pass;
Choosing to buy locally or from someone else, or taking a pass, is decline, never buy_offer.
Do not mark decline for timing, quantity or finish preferences, or when still buying from us,
selecting another line, asking for an invoice or how to order/pay, even after buying elsewhere.
high_price: says it costs too much (not itself a discount request); thanks: includes thanks.
A form of address or negated complaint about cost is never high_price.
For a whole bumper, hood, door, fender or trunk lid choose T45 with or without a shipping question.
These panels cannot be shipped by courier. For that item use T45 alone, never add destination
or shipping templates (including T10) or T32. Exclude handles, sensors, brackets and moldings.
A request only for a photo of a panel is T09 alone, never T45.
Do not infer a cancellation, a complaint, a discount request or a need for more identifiers
from a refusal. If it also contains a question, describe that question in uncovered_topic in Russian.
buy_offer: accepts our quoted parts or asks how to order them. For offer_lines list only
1-based positions explicitly selected in our latest offer (including ordinals), never prices,
quantities, years or part numbers. Leave empty when unclear. payment_method and T49 mean
an actual question about payment methods, never just how to order.
new_photo means a request for real photos of a new part before purchase (T09).
Referring to, sending or offering the customer's own photo is never new_photo or T09.
For an image with text and no VIN or part number use T29 for identification, unless asking us for photos.
A photo request alone never implies a price request. used means a second-hand item.
other_make / T86: asking for a non-Korean vehicle part by make or OEM number.
Hyundai, Kia, Genesis, KGM, SsangYong, Renault Korea/Samsung, GM Korea, Chevrolet and Daewoo
are supported. Mark korean_equipment for Korean special or construction machinery.
renault_korea: Renault Korea/Samsung parts including SM3/5/6/7, QM3/5/6, XM3, Arkana,
Koleos, Talisman, Renault Master. T87 only if no OEM number and not an engine or gearbox.
airbag / T46: the airbag itself even without a shipping question. Use airbag_component
instead for an airbag control unit, sensor or clock spring.
Exclude parts without airbags and questions about SRS lights, warnings or errors from airbag/T46.
named_part_price: asks for price or availability of a part named in words. Freight alone
is not part price. Mark compatibility only for actual fitment questions, never just a VIN.
"""

DECLINE = re.compile(
    r"\b(?:i(?:'ll| will) pass|(?:don'?t|do not|no longer) (?:need|want) (?:it|them|this|these|that)"
    r"|(?:won't|will not|not going to) (?:order|buy)|(?:bought|found) (?:it |them )?(?:elsewhere|somewhere else)"
    r"|не (?:беру|буду (?:заказывать|брать|покупать))|больше не нуж\w*|наш[её]л\w* в другом месте"
    r"|(?:ya )?no (?:lo |la |los |las )?(?:necesito|quiero|comprar[ée]|voy a comprar|voy a pedir)(?:lo|la|los|las)?"
    r"|(?:lo |la )?encontr[ée] en ot\w+|mejor paso|lo dejar[ée] pasar"
    r"|لن (?:أ|ا)(?:طلب|شتري)\w*|(?:لم أعد|لا) (?:أ|ا)حتاج\w*|وجدت\w* في مكان آخر)\b", re.I
)
PREFERENCE = re.compile(
    r"\b(?:don'?t|do not) (?:need|want) (?:it|them|this|these|that) "
    r"(?:(?:so |that )?urgently|(?:right )?now|today|all|(?:to be )?painted|in a hurry)\b", re.I
)
INVOICE = re.compile(
    r"\b(?:pay request|payment link|payment details|send (?:me )?(?:the |an )?invoice)\b", re.I
)
# Drop forms of address and negated phrases locally: a later price complaint still counts.
PRICE_EXCLUSION = re.compile(
    r"\b(?:(?:not|isn't|is not|no|не|pas|não|non)\s+(?:(?:very|too|so|that|muy|trop|очень|так)\s+)?"
    r"(?:expensive|pricey|high|дорог\w*|car[oa]s?|ch[eè]re?s?)"
    r"|(?:дорог(?:ой|ая|ие)|ch[eè]re?s?|car[oa]s?)\s+"
    r"(?:друзья|друг|коллеги|monsieur|madame|ami[e]?s?|amig[oa]s?|[\w-]+(?=\s*[,!]))"
    r"|(?:дорог(?:ой|ая|ие)|ch[eè]re?s?|car[oa]s?),\s*(?:добрый|здравств\w*|bonjour|merci|obrigad[oa]))\b",
    re.I,
)
HIGH_PRICE = re.compile(
    r"\b(?:(?:too |very |so )?(?:expensive|pricey)|price (?:is )?(?:too )?high"
    r"|дорог(?:о(?:вато)?|ой|ая|ие|ое|ущ(?:ий|ая|ие|ее))"
    r"|car[oa]s?|precio (?:es )?(?:muy )?alto|غال[يى]?\w*|السعر مرتفع|ch[eè]re?s?|teuer)\b", re.I
)
THANKS = re.compile(r"\b(?:thank(?:s| you)|gracias|спасибо|благодар\w*|شكرا|أشكرك\w*|merci|obrigad[oa]|danke)\b", re.I)
BUY = re.compile(
    r"\b(?:i(?:'ll| will) (?:take|buy|order)|(?:i|we) (?:want|would like) to (?:buy|order|purchase)"
    r"|(?:я )?беру|хочу (?:купить|заказать)|quiero (?:comprar|pedir)|أريد (?:شراء|طلب))\b", re.I
)
ORDER_FROM_US = re.compile(
    r"\b(?:how (?:can |do |should )?(?:i |we )?(?:to )?(?:place (?:an |the )?order|order|buy|purchase)"
    r"|(?:order|buy|purchase|take) (?:it |them )?from you|(?:беру|куплю|закажу|купить|заказать) у вас"
    r"|как (?:оформить заказ|заказать)|c[oó]mo (?:puedo )?(?:comprar|pedir)|كيف أطلب)\b", re.I
)
# Keep the seller tied to the purchase, not to an unrelated clause or a past order.
BUY_ELSEWHERE = re.compile(
    r"\b(?:take a pass"
    r"|(?:buy|order|purchase|take)(?:\s+(?!(?:and|but|from|to|not)\b)[\w'-]+){0,4}\s+"
    r"(?:locally|elsewhere|somewhere else|(?:here )?in (?:my|our) country"
    r"|from (?:someone else|another (?:seller|dealer|supplier|shop|store)"
    r"|(?:a |the |my |our )?local (?:dealer|seller|supplier|shop|store)))"
    r"|(?:куплю|закажу|возьму|купить|заказать|взять)(?:\s+(?!(?:и|но|не|у)\b)[\w-]+){0,3}\s+"
    r"(?:у себя|в другом месте|у друг(?:ого|их)|у местн\w+|в сво[её]м городе)"
    r"|(?:comprar|pedir)(?:[ée]|emos)?(?:lo|la|los|las)?\s+"
    r"(?:localmente|en otro (?:sitio|lugar)|a otro vendedor|en mi pa[ií]s)"
    r"|(?:سأشتري|سأطلب)(?:ه|ها)?\s+(?:محليا|من بائع آخر|من مكان آخر|في بلدي))\b", re.I
)
NEGATED_PURCHASE = re.compile(
    r"\b(?:(?:can't|cannot|couldn't|won't|don't|not|never)(?:\s+(?:want|able) to)?\s+"
    r"(?:take|buy|order|purchase|get)|не (?:беру|куплю|закажу|возьму|(?:хочу|могу)(?: купить| заказать)?)"
    r"|no quiero(?: comprar| pedir)?|لا أريد)\b", re.I
)
ORDINAL = re.compile(
    r"\bi(?:'ll| will) (?:take|buy|order) (?:the )?(first|second|third)\b"
    r"(?: (?:one|item|part))?(?=\s*(?:$|[.!?]|,?\s*please\b))", re.I
)
METHOD = re.compile(
    r"\b(?:how (?:do i |can i |to )?pay|payment (?:methods?|options?)|(?:can|may|could) (?:i|we) pay(?=\s*[?؟!])"
    r"|pay (?:with|by|via|without)|accept (?:credit|debit|paypal|cards?|bank)"
    r"|как оплатить|способ\w* оплат\w*|pagar con|c[oó]mo (?:puedo )?pagar|طرق الدفع)\b", re.I
)
# Match the object of the request, never just a photo somewhere later in the block.
_PHOTOS = (r"(?:(?:a|an|the|any|some|more|real|actual|new|clear|additional|close-up|detailed)\s+){0,5}"
           r"(?:photos?|pictures?|images?|pics?)\b"
           r"(?!\s+(?:(?:that|which) )?(?:i|we) (?:have )?(?:sent|attached|shared)\b)")
_RU_PHOTOS = r"(?:[, ]*пожалуйста[, ]*)?\s*(?:(?:реальн\w*|нов\w*|ещ[её])\s+)?фото(?:графи\w*)?\b"
PHOTO_REQUEST = re.compile(
    r"(?:^\s*|[.!?,;:\n]\s*|\b(?:please|kindly|(?:can|could|will|would) you|you to)\s+)"
    r"(?:please\s+)?(?:send|show|provide|share|take)\s+(?:(?:me|us)\s+)?" + _PHOTOS
    + r"|\b(?:(?:can|could|may) (?:i|we) (?:see|get|have)|(?:do you|would you happen to) have"
    r"|(?:i|we) (?:want|would like) to see)\s+" + _PHOTOS
    + r"|\b(?:пришлите|пришли|покажите|покажи|отправьте|вышлите|можно)\b" + _RU_PHOTOS
    + r"|\b(?:pued[eo]s? (?:enviarme|mandarme|ver)|env[ií]ame|m[aá]ndame) (?:una?s? )?fotos?\b",
    re.I,
)
PHOTO_HINT = re.compile(
    r"(?:^\s*|\b(?:i|we) )(?:need|want|request)\s+" + _PHOTOS
    + r"|^\s*(?:any|real|actual)\s+" + _PHOTOS
    + r"|\bнужн[аыо]\b" + _RU_PHOTOS, re.I
)
USED = re.compile(r"\b(?:used|second[ -]?hand|б/у|occasion|usad[oa]s?|مستعمل\w*)\b", re.I)
PRICE = re.compile(
    r"\b(?:prices?|how much|cost of (?:this|the)|available|availability|stock|do you have|"
    r"сколько стоит|цен[ауы]|в наличии|precios?|cu[aá]nto cuesta|disponible|سعر|متوفر)\b", re.I
)
PART = re.compile(r"\b(?:shock absorbers?|struts?|filters?|brake pads?|headlights?|bumpers?|mirrors?|"
                  r"pumps?|sensors?|radiators?|радиатор\w*|амортизатор\w*|фильтр\w*|фар[аыу]|колодк\w*)\b", re.I)
RENAULT = re.compile(
    r"\b(?:renault (?:korea|samsung|master)|sm[3567]|qm[356]|xm3|arkana|koleos|talisman"
    r"|рено (?:самсунг|мастер)|аркана|колеос|талисман)\b", re.I
)
KOREAN = re.compile(
    r"\b(?:hyundai|kia|genesis|kgm|ssang[ -]?yong|gm(?: korea)?|chevrolet|chevy|daewoo"
    r"|х[еёэ]нда[ий]|хундай|киа|шевроле|дэу)\b", re.I
)
OTHER = re.compile(
    r"\b(?:vw|volkswagen|mitsubishi|toyota|audi|bmw|nissan|honda|mazda|ford|skoda|"
    r"mercedes|lexus|citro[eë]n|peugeot|subaru|suzuki|land rover|volvo|porsche|"
    r"фольксваген|митсубиси|тойота|бмв|мерседес|ниссан|хонда|تويوتا|ميتسوبيشي)\b", re.I
)
EQUIPMENT = re.compile(
    r"\b(?:excavator|forklift|bulldozer|экскаватор\w*|погрузчик\w*|спецтехник\w*)\b", re.I
)
AIRBAG = re.compile(
    r"\b(?:air[ -]?bags?|подуш\w* безопасности|bolsas? de (?:aire|ar)|"
    r"(?:ال)?وسا(?:دة|ئد) (?:ال)?هوائية|hava yastığı)\b|安全气囊|에어백", re.I
)
AIRBAG_EXCLUSION = re.compile(
    r"\b(?:(?:without|w/o|no)\s+(?:(?:an?|the|driver'?s?|passenger|side|front)\s+)*air[ -]?bags?"
    r"|без (?:передн\w+ |водительск\w+ )?подуш\w*(?: безопасности)?"
    r"|(?:air[ -]?bag|srs) (?:warning light|light|warning|error|fault|indicator)s?"
    r"|(?:ошибк\w*|ламп\w*|индикатор) (?:srs|подуш\w*(?: безопасности)?))\b", re.I
)


def requests_airbag(words, classified):
    remaining = AIRBAG_EXCLUSION.sub(" ", words)
    return bool(AIRBAG.search(remaining) or (classified and remaining == words))


COMPONENT = re.compile(
    r"\b(?:control (?:unit|module)|unit assy.[as]?(?:air ?bag|srs)|controller|ecu|srs ?cm|"
    r"sensors?|clock[ -]?spring|spiral cable|contact reel|датчик\w*|шлейф\w*|блок\w* управления"
    r"|unidad de control|حساس|وحدة تحكم)\b", re.I
)
USD = re.compile(r"(?:\bUSD\s*|\$\s*)(\d{1,8}(?:[.,]\d{1,2})?)\b|\b(\d{1,8}(?:[.,]\d{1,2})?)\s*(?:USD\b|\$)", re.I)
AVAILABILITY = re.compile(r"\b(?:unavailable|available|out of stock|in stock|в наличии|нет в наличии|disponible|متوفر)\b", re.I)
INDEX = re.compile(
    r"(?:\b(?:items?|lines?|positions?|numbers?|позиц\w*|позици[ию]|art[ií]culos?|piezas?)\s*|[#№])"
    r"((?:[#№]?\d{1,3}\b(?:\s*(?:,|،|&|and|y|и|و|\+)\s*)?)+)", re.I
)
ASK_DATA = {"T29", "T32", "T35", "T36"}
ORDER = {"order_status", "tracking", "order_amount"}
MESSAGES = {
    "declined": "Клиент отказался от заказа: ответ на усмотрение менеджера",
    "price_objection": "Клиент считает цену высокой: решает менеджер",
    "photo_order": "Клиент просит фото детали. Проверьте, поступила ли она по заказу",
    "korean_equipment": "Запрос по корейской спецтехнике требует проверки менеджера",
    "vin_lookup": "Подберите номер детали по VIN",
}


def offer_history(outgoing):
    """Newest first. Accept explicit USD rows and the next-line price of T33/T77."""
    from app.services.draft_assembly import URL, features

    answered = False
    latest: dict[str, str] = {}
    for message in outgoing[:3]:
        text = URL.sub(" ", message)
        answered |= bool(USD.search(text) or AVAILABILITY.search(text))
        if latest or not USD.search(text):
            continue
        pending = ""
        rows = {}
        for line in text.splitlines():
            if not line.strip():
                continue
            numbers = features([{"text": line, "kind": "text"}])["parts"]
            match = USD.search(line)
            if len(numbers) == 1 and re.match(r"^\s*(?:•|[-*]|\d+[.)])\s+", line):
                # Include unpriced rows so actual list positions stay stable.
                rows.setdefault(numbers[0], "")
            if match:
                number = numbers[0] if len(numbers) == 1 else pending if not numbers else ""
                if number and not re.search(r"shipping (?:cost|price)|freight|total\s*:", line, re.I):
                    rows[number] = (match[1] or match[2]).replace(",", ".")
            pending = numbers[0] if len(numbers) == 1 and not match else ""
        if any(rows.values()):
            latest = rows
    return latest, answered


def selected_numbers(f, d, offer):
    if f["parts"]:
        return f["parts"]
    listed = [int(n) for group in INDEX.findall(f["wording"]) for n in re.findall(r"\d+", group)]
    indices = set(listed or d.offer_lines)
    if not indices and (match := ORDINAL.search(f["wording"])):
        indices = {("first", "second", "third").index(match[1].lower()) + 1}
    if not indices or min(indices) < 1 or max(indices) > len(offer):
        return list(offer)
    return [number for i, number in enumerate(offer, 1) if i in indices]


async def photo_in_progress(snapshot, days):
    """A waybill can predate handoff. Only a terminal status rules out a recent order."""
    final = order_status.SHIPPED | {"Отменён", "Отменен", "Отмена", "Отменить", "Возврат"}
    today = order_status.now().astimezone(order_status.KST).date()
    clients = snapshot.get("clients") or snapshot.get("candidates") or []
    try:
        async with asyncio.timeout(order_status.TIMEOUT):
            for client in clients:
                for order in client.get("orders", []):
                    if order.get("cancelled") or order.get("fully_returned"):
                        continue
                    status = (order.get("status") or "").strip()
                    if status:
                        if status not in final:
                            return True
                        continue
                    day = order_status.order_date(order)
                    if day and (today - day).days >= days:
                        continue
                    if not (order.get("order_id") or order.get("number_1c") and day and order.get("project")):
                        return True
                    detail = await order_status.checked_card(order)
                    if detail.status.strip() not in final and not (
                        detail.amount > 0 and detail.refunded >= detail.amount
                    ):
                        return True
    except (TimeoutError, HTTPException, OneCError, OSError, ValueError):
        return True
    return False


class Selection:
    """One block, first scoped to server evidence and then to checked supplier rows."""

    def __init__(self, d, f, history, ctx):
        offer, answered = history
        words = re.sub(r"[\u064b-\u065f]", "", f["wording"].replace("’", "'"))
        signals = set(d.sales_signals)
        choices = set(d.templates)
        self.words = words
        self.signals = signals
        self.airbag_intent = requests_airbag(
            words, "airbag" in signals or ("T46" in choices and not f["parts"])
        )
        self.notes: list[str] = []
        self.airbags: list[str] = []
        self.airbag_only = False
        self.active_order = False
        self.method = bool("payment_method" in signals or METHOD.search(words))
        self.order = bool(f["orders"] or ORDER.intersection(d.facts) or d.delay_complaint
                          or choices.intersection({"T19", "T21"}))
        self.used = bool(f["product"] or f["named_site"] or USED.search(words) or "used" in signals
                         or re.search(r"(?<!\w)korean\.parts\b", words, re.I))
        positive = NEGATED_PURCHASE.sub(" ", words)
        elsewhere = BUY_ELSEWHERE.search(positive)
        # A separate, explicit choice can follow a refusal. A generic verb cannot
        # override a classified decline in languages beyond the local patterns.
        remaining = positive[elsewhere.end():] if elsewhere else positive
        buying = bool(ORDER_FROM_US.search(remaining) or ORDINAL.search(remaining))
        if not (buying or elsewhere):
            selection = d.offer_lines or INDEX.search(positive)
            buying = "buy_offer" in signals or bool(
                BUY.search(positive) and ("decline" not in signals or selection)
            )
        invoice = d.invoice_request or "T42" in choices or INVOICE.search(words)
        refusal = PREFERENCE.sub(" ", words)
        self.declined = not (self.order or buying or invoice or self.method) and bool(
            (answered or "decline" in signals) and (elsewhere or DECLINE.search(refusal))
            or ("decline" in signals and refusal == words)
        )
        self.thanks = bool(THANKS.search(words) or "thanks" in signals)
        self.expensive = "high_price" in signals or bool(
            answered and HIGH_PRICE.search(PRICE_EXCLUSION.sub(" ", words))
        )
        self.question = bool(re.search(r"[?؟？]", words))
        self.photo = not self.used and bool(
            "new_photo" in signals or "T09" in choices or PHOTO_REQUEST.search(words)
            or (not f["photo"] and PHOTO_HINT.search(words))
        )
        price_words = PRICE.search(words) and not re.search(
            r"how much (?:is|for|will|does) (?:the )?(?:shipping|delivery|freight)", words, re.I)
        self.price = bool("named_part_price" in signals or price_words or
                          (not self.photo or d.topics > 1) and (
                              d.price_request != "none" or set(d.facts) & {"price", "supplier_availability"}))
        self.named = bool(d.part_kinds or "named_part_price" in signals or PART.search(words))
        self.wholesale = bool(d.wholesale or BULK.search(words) or 57 in d.prohibitions or "T51" in choices)
        self.equipment = bool("korean_equipment" in signals or EQUIPMENT.search(words) and (
            KOREAN.search(words) or re.search(r"\b(?:doosan|korean|корейск\w*)\b", words, re.I)))
        self.renault = bool("renault_korea" in signals or RENAULT.search(words) or "T87" in choices)
        self.foreign = bool(not (self.wholesale or self.renault or self.equipment or self.order
                                 or self.used or KOREAN.search(words))
                            and ("other_make" in signals or OTHER.search(words) or "T86" in choices))
        self.offer: dict[str, str] = {}
        if offer and buying and not (self.order or d.payment_reported or self.used or invoice):
            numbers = selected_numbers(f, d, offer)
            if set(numbers).intersection(offer):
                self.offer = offer
                f["parts"] = numbers
                self.notes.append("Клиент готов заказать. Проверьте, что в ответе нужные позиции")
        if (self.expensive or self.declined) and 56 in d.prohibitions and not re.search(
            r"discount|promo ?code|скидк|промокод|descuento|خصم|remise", words, re.I
        ):
            d.prohibitions = [p for p in d.prohibitions if p != 56]
        self.local = ctx.get("part_catalog") or {}

    def needs_catalog(self, normal, f):
        if not f["parts"] or self.active_order or self.equipment:
            return False
        if self.photo and not self.price:
            return False
        return bool(normal or self.offer or self.foreign or self.renault or self.photo and self.price
                    or re.search(r"\bprices? (?:for|of)\b", self.words, re.I)
                    or self.airbag_intent)

    def apply_catalog(self, f, quotes, answers):
        """Remove restricted rows from both rendering and supplier escalation."""
        if any(self.local.get(n) for n in f["parts"]) or any(recognized_number(q) for q in quotes):
            self.foreign = False
        if self.offer:
            for a in answers:
                old = self.offer.get(a.number)
                if old and a.price and Decimal(old) != Decimal(a.price):
                    self.notes.append(f"Цена изменилась: было {old}, стало {a.price} ({a.number})")

        named = self.airbag_intent
        component = bool("airbag_component" in self.signals or COMPONENT.search(self.words))
        self.airbag_only = not f["parts"] and named and not component
        descriptions = {a.number: a.description for a in answers}
        for number in f["parts"]:
            names = [entry["name"] for entry in self.local.get(number, [])]
            names.append(descriptions.get(number, ""))
            airbag = any(requests_airbag(name, False) for name in names)
            accessory = any(COMPONENT.search(name) for name in names)
            if accessory or component and len(f["parts"]) == 1:
                continue
            if airbag or (named and not component and (len(f["parts"]) == 1 or not any(names))):
                self.airbags.append(number)
        if self.airbags:
            restricted = set(self.airbags)
            self.airbag_only = restricted == set(f["parts"])
            self.notes.append("Подушки безопасности не отправляем: " + ", ".join(self.airbags))
            quotes[:] = [q for q in quotes if q["number"] not in restricted]
            answers[:] = [a for a in answers if a.number not in restricted]
        if self.foreign:
            quotes.clear()
            answers.clear()

    def choose(self, d, f, selected, cards, compatible, answers, vin, result):
        """Apply special cases after hard prohibitions, before general template selection."""
        def approved(code, *, topic=""):
            c = cards.get(code)
            if not c or c.get("review") or c.get("mode") == "manual" or not c.get("active", True):
                return result("human", "card_unavailable", [])
            reply = result("options" if topic else "template", ids=[code])
            reply["uncovered_topic"] = topic
            return reply

        selected[:] = [k for k in selected if k not in {"T09", "T86", "T87", "T46"}
                       and (k != "T49" or self.method)]
        if self.order or d.payment_reported:
            return None
        if self.airbag_only:
            topic = d.uncovered_topic if not f["parts"] and d.topics > 1 else ""
            return approved("T46", topic=topic)
        if self.airbags:
            selected[:] = ["T46", *(k for k in selected if k not in ASK_DATA | {"T10", "T41", "T43", "T54"})]
        if self.equipment:
            return result("human", "korean_equipment", [])
        if self.declined:
            selected[:] = [k for k in selected if k not in ASK_DATA]
            if not (answers or selected or self.method):
                if not self.thanks:
                    return result("human", "declined", ["T66"] if "T66" in cards else [])
                topic = ""
                if self.question:
                    topic = d.uncovered_topic or ("Цена камеры" if re.search(
                        r"camera|камер|cámara|كاميرا", self.words, re.I) else "Уточнение цены детали")
                return approved("T66", topic=topic)
        elif self.expensive and not (self.question or self.offer or self.method or answers):
            return result("human", "price_objection", [])
        if self.foreign:
            return approved("T86")
        if self.renault and not (f["parts"] or self.wholesale or self.used or compatible):
            return approved("T87")
        if self.method and "T49" in cards and "T49" not in selected:
            selected.append("T49")
        if self.offer or self.method or self.photo:
            selected[:] = [k for k in selected if k not in {"T29", "T32", "T35"}]
        if self.photo:
            if self.active_order:
                return result("human", "photo_order", ["T09"] if "T09" in cards else [])
            if not (self.price or selected or compatible):
                return approved("T09")
            selected.append("T09")
        if (vin and not f["parts"] and self.named and not (
            compatible or self.used or self.method or self.offer or self.declined or d.invoice_request
            or d.courtesy_only or "T70" in selected or "T42" in selected or INVOICE.search(self.words)
            or (not self.price and (self.photo or self.wholesale or d.greeting_only or d.no_reply
                                    or set(d.facts) - {"price", "supplier_availability"}
                                    or set(selected) - ASK_DATA))
        )):
            if (re.search(r"shock absorbers?|амортизатор\w*", self.words, re.I)
                    and re.search(r"ship|deliver|доставк", self.words, re.I)
                    and "T43" in cards and "T43" not in selected):
                selected.append("T43")
            return result("human", "vin_lookup", selected)
        return None
