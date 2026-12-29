"""Resolve a market from CRM evidence without sending customer data to a classifier."""

import re
import unicodedata

from iso3166 import countries

from app.integrations.onec import phone_country
from app.services.onec_customers import lookup_phone

# ISO codes plus the Russian names used by 1C. Standard short labels follow
# Intl.DisplayNames("ru", {type: "region"}); aliases include common export variants.
_NAMES = """
AD Андорра|AE ОАЭ|AF Афганистан|AG Антигуа и Барбуда|AI Ангилья|AL Албания|AM Армения|AO Ангола
AQ Антарктида|AR Аргентина|AS Американское Самоа|AT Австрия|AU Австралия|AW Аруба
AX Аландские острова|AZ Азербайджан|BA Босния и Герцеговина|BB Барбадос|BD Бангладеш|BE Бельгия
BF Буркина-Фасо|BG Болгария|BH Бахрейн|BI Бурунди|BJ Бенин|BL Сен-Бартелеми
BM Бермудские острова|BN Бруней|BO Боливия|BQ Бонэйр, Синт-Эстатиус и Саба|BR Бразилия
BS Багамы|BT Бутан|BV остров Буве|BW Ботсвана|BY Беларусь|BZ Белиз|CA Канада
CC Кокосовые острова|CD Конго - Киншаса|CF Центрально-Африканская Республика
CG Конго - Браззавиль|CH Швейцария|CI Кот-д’Ивуар|CK острова Кука|CL Чили|CM Камерун|CN Китай
CO Колумбия|CR Коста-Рика|CU Куба|CV Кабо-Верде|CW Кюрасао|CX остров Рождества|CY Кипр|CZ Чехия
DE Германия|DJ Джибути|DK Дания|DM Доминика|DO Доминиканская Республика|DZ Алжир|EC Эквадор
EE Эстония|EG Египет|EH Западная Сахара|ER Эритрея|ES Испания|ET Эфиопия|FI Финляндия|FJ Фиджи
FK Фолклендские острова|FM Федеративные Штаты Микронезии|FO Фарерские острова|FR Франция
GA Габон|GB Великобритания|GD Гренада|GE Грузия|GF Французская Гвиана|GG Гернси|GH Гана
GI Гибралтар|GL Гренландия|GM Гамбия|GN Гвинея|GP Гваделупа|GQ Экваториальная Гвинея|GR Греция
GS Южная Георгия и Южные Сандвичевы острова|GT Гватемала|GU Гуам|GW Гвинея-Бисау|GY Гайана
HK Гонконг|HM острова Херд и Макдональд|HN Гондурас|HR Хорватия|HT Гаити|HU Венгрия
ID Индонезия|IE Ирландия|IL Израиль|IM остров Мэн|IN Индия
IO Британская территория в Индийском океане|IQ Ирак|IR Иран|IS Исландия|IT Италия|JE Джерси
JM Ямайка|JO Иордания|JP Япония|KE Кения|KG Киргизия|KH Камбоджа|KI Кирибати|KM Коморы
KN Сент-Китс и Невис|KP КНДР|KR Республика Корея|KW Кувейт|KY острова Кайман|KZ Казахстан
LA Лаос|LB Ливан|LC Сент-Люсия|LI Лихтенштейн|LK Шри-Ланка|LR Либерия|LS Лесото|LT Литва
LU Люксембург|LV Латвия|LY Ливия|MA Марокко|MC Монако|MD Молдова|ME Черногория|MF Сен-Мартен
MG Мадагаскар|MH Маршалловы острова|MK Северная Македония|ML Мали|MM Мьянма (Бирма)|MN Монголия
MO Макао|MP Северные Марианские острова|MQ Мартиника|MR Мавритания|MS Монтсеррат|MT Мальта
MU Маврикий|MV Мальдивы|MW Малави|MX Мексика|MY Малайзия|MZ Мозамбик|NA Намибия
NC Новая Каледония|NE Нигер|NF остров Норфолк|NG Нигерия|NI Никарагуа|NL Нидерланды|NO Норвегия
NP Непал|NR Науру|NU Ниуэ|NZ Новая Зеландия|OM Оман|PA Панама|PE Перу|PF Французская Полинезия
PG Папуа — Новая Гвинея|PH Филиппины|PK Пакистан|PL Польша|PM Сен-Пьер и Микелон
PN острова Питкэрн|PR Пуэрто-Рико|PS Палестинские территории|PT Португалия|PW Палау|PY Парагвай
QA Катар|RE Реюньон|RO Румыния|RS Сербия|RU Россия|RW Руанда|SA Саудовская Аравия
SB Соломоновы острова|SC Сейшельские острова|SD Судан|SE Швеция|SG Сингапур|SH остров Св. Елены
SI Словения|SJ Шпицберген и Ян-Майен|SK Словакия|SL Сьерра-Леоне|SM Сан-Марино|SN Сенегал
SO Сомали|SR Суринам|SS Южный Судан|ST Сан-Томе и Принсипи|SV Сальвадор|SX Синт-Мартен|SY Сирия
SZ Эсватини|TC Тёркс и Кайкос|TD Чад|TF Французские Южные территории|TG Того|TH Таиланд
TJ Таджикистан|TK Токелау|TL Восточный Тимор|TM Туркменистан|TN Тунис|TO Тонга|TR Турция
TT Тринидад и Тобаго|TV Тувалу|TW Тайвань|TZ Танзания|UA Украина|UG Уганда
UM Внешние малые острова (США)|US Соединенные Штаты|UY Уругвай|UZ Узбекистан|VA Ватикан
VC Сент-Винсент и Гренадины|VE Венесуэла|VG Виргинские острова (Великобритания)
VI Виргинские острова (США)|VN Вьетнам|VU Вануату|WF Уоллис и Футуна|WS Самоа|YE Йемен
YT Майотта|ZA Южно-Африканская Республика|ZM Замбия|ZW Зимбабве
GB UK|GB U.K.|GB Britain|GB Great Britain|GB United Kingdom|GB England|GB Scotland|GB Wales
GB Англия|GB Соединенное Королевство|US USA|US U.S.A.|US United States|US США
US Соединенные Штаты Америки|KR South Korea|KR Republic of Korea|KR Южная Корея|KR Корея Республика
SC Сейшелы|ZA Южная Африка|ZA ЮАР|ZA Republic of South Africa|RU Russia|RU РФ|RU Российская Федерация
HK Hong Kong SAR|MO Macau|MO Macao SAR|BN Brunei|SZ Swaziland|SZ Свазиленд|NZ Aotearoa
TZ Tanzania|TL East Timor|JP 日本|KR 대한민국|DE Deutschland|CY Republic of Cyprus
BM Бермуды|KY Каймановы острова|FK Falkland Islands|VG British Virgin Islands
VI US Virgin Islands|VI U.S. Virgin Islands|VI United States Virgin Islands|BS The Bahamas
VG Virgin Islands, British|VI Virgin Islands, U.S.|KR Korea, Republic of
AE UAE|AE Объединенные Арабские Эмираты|TR Turkey|VN Vietnam
"""


def _normalized(value: str) -> str:
    text = unicodedata.normalize("NFKD", value.casefold())
    plain = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^\w]+", " ", unicodedata.normalize("NFC", plain)).strip()


_ISO = {
    _normalized(name): country.alpha2
    for country in countries
    for name in (country.alpha2, country.alpha3, country.name, getattr(country, "apolitical_name", None))
    if name
}
# First occurrence is the Russian display name. Later entries are lookup aliases.
COUNTRY_NAMES: dict[str, str] = {}
for _row in _NAMES.splitlines():
    for _item in _row.split("|"):
        if _item:
            COUNTRY_NAMES.setdefault(_item[:2], _item[3:])
            _ISO[_normalized(_item[3:])] = _item[:2]


def iso_country(value) -> str:
    """Match complete country fields only. An unknown value must allow the next source."""
    if not isinstance(value, str) or len(value) > 160:
        return ""
    return _ISO.get(_normalized(value), "")


# Explicit steering position only. The side of a particular headlight or door
# and a country's traffic rules do not describe the steering wheel of this car.
_DRIVE = re.compile(
    r"(?P<RHD>\b(?:rhd|right ?hand drive|right hand steering|steering wheel (?:on (?:the )?)?right"
    r"|прав(?:ы[им]|ого|ом) рул(?:ь|ем|я|е|ю)|праворул\w*|руль (?:справа|с правои стороны)"
    r"|(?:volante|direccion) (?:a la |a |al lado |en el lado )?derech[oa]"
    r"|volante (?:a |do lado )?direit[oa]|(?:volant|conduite) a droite|guida a destra"
    r"|sag(?:dan)? direksiyon(?:lu)?|rechtslenker|setir kanan|(?:المقود|الدركسيون|مقود) (?:على )?(?:ال)?يمين)\b"
    r"|右ハントル|右舵|右軚|右驾|右駕|右侧驾驶|우핸들)"
    r"|(?P<LHD>\b(?:lhd|left ?hand drive|left hand steering|steering wheel (?:on (?:the )?)?left"
    r"|лев(?:ы[им]|ого|ом) рул(?:ь|ем|я|е|ю)|леворул\w*|руль (?:слева|с левои стороны)"
    r"|(?:volante|direccion) (?:a la |a |al lado |en el lado )?izquierd[oa]"
    r"|volante (?:a |do lado )?esquerd[oa]|(?:volant|conduite) a gauche|guida a sinistra"
    r"|sol(?:dan)? direksiyon(?:lu)?|linkslenker|setir kiri|(?:المقود|الدركسيون|مقود) (?:على )?(?:ال)?يسار)\b"
    r"|左ハントル|左舵|左軚|左驾|左駕|左侧驾驶|좌핸들)"
)
_NEGATED = re.compile(r"\b(?:not|isn t|не|no|pas|ليس|ليست) (?:a )?$")


def explicit_drive(incoming_texts) -> str:
    """Read the current block and up to 30 days of incoming texts, newest first."""
    for text in reversed(tuple(incoming_texts)):
        words = _normalized(text or "")
        sides = {
            match.lastgroup
            for match in _DRIVE.finditer(words)
            if match.lastgroup and not _NEGATED.search(words, 0, match.start())
        }
        if len(sides) == 1:
            return sides.pop()
    return ""


def market_customer(conversation, customer, incoming_texts, cfg, *, snapshot=None) -> dict:
    """Use the same identity-checked 1C snapshot as the order lookup in collect()."""
    if snapshot is not None:
        clients = snapshot.get("clients") if snapshot.get("status") == "matched" else []
    else:
        phone = lookup_phone(conversation)
        valid = phone and phone == conversation.onec_phone and conversation.onec_checked_at
        clients = conversation.onec_clients if valid and not conversation.onec_error else []

    country, source = "", ""
    if clients and len(clients) == 1:
        account = clients[0]
        country = iso_country(account.get("Default_address_country") or account.get("country"))
        if country:
            source = "по данным 1С"
    if not country and customer:
        country = iso_country(customer.country)
        if country:
            source = "по карточке клиента"
    if not country:
        country = iso_country(phone_country(conversation.phone))
        if country:
            source = "по коду телефона"

    return {
        "country": country,
        "source": source,
        "drive": explicit_drive(incoming_texts),
        "partner": bool(customer and customer.customer_type == "partner"),
    }
