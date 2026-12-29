"""Private warnings for the author. Never add warning text to outgoing messages."""
import re

from app.integrations.onec import phone_country
from app.services.dialog_languages import client_language
from app.services.market_country import COUNTRY_NAMES

CYRILLIC = re.compile(r"[\u0400-\u0481\u048a-\u052f]{3,}")
LANGUAGES = {"ru", "uk", "be", "bg", "sr", "mk", "kk", "ky", "tg", "mn"}
STRONG = re.compile(r"\*\*[^*\n]+?\*\*")
TABLE_RULE = re.compile(r"[|:\s-]+")


def markup(line):
    return (
        STRONG.search(line) is not None
        or line.startswith("# ")
        or (len(line) >= 2 and line[0] == line[-1] == "|")
        or ("|" in line and "-" in line and TABLE_RULE.fullmatch(line))
        or line.startswith("```")
        or re.sub(r"[*#:\s]", "", line).casefold() == "ответклиенту"
    )


def warnings(text, country, language, translated, cfg):
    if not cfg.confirm_service_text:
        return []
    result = []
    if not translated and country not in cfg.cyrillic_countries and language.split("-")[0] not in LANGUAGES:
        match = CYRILLIC.search(text)
        if match:
            name = COUNTRY_NAMES.get(country)
            label = f"{name} ({country})" if name else country
            location = f"страна клиента — {label}" if country else "страна клиента неизвестна"
            fragment = text[match.start():].splitlines()[0][:80]
            result.append(f"В тексте есть русские слова, а {location}: «{fragment}»")
    for line in text.splitlines():
        if markup(line.strip()):
            result.append(f"В тексте есть служебная разметка: «{line.strip()[:80]}»")
            break
    return result


def author_warnings(text, chat, customer, translated, cfg):
    return warnings(text, phone_country(chat.phone or ""), client_language(customer), translated, cfg)
