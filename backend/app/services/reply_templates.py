"""Approved English quick replies. Only declared slots may change during rendering."""
import json
import re
from pathlib import Path
from urllib.parse import quote, urlsplit

from sqlalchemy import select, text

from app.models import QuickReply, QuickReplyRevision
from app.services.order_numbers import display_number

SEED = Path(__file__).resolve().parents[1] / "template_data" / "replies_v1.json"
SLOTS = {
    "[INVOICE ID]": "invoice_id",
    "[CARRIER]": "carrier", "[SHIP DATE]": "ship_date", "[TRACKING LINK]": "tracking_link",
    "[ORDER NUMBER]": "order_no", "[PART NUMBER]": "part_no", "[DATE]": "date",
    "[AMOUNT]": "amount", "[PRICE]": "amount", "[TRACKING NUMBER]": "tracking",
    "[L × W × H cm]": "dimensions", "[DESCRIPTION]": "description", "[QTY]": "qty",
    "[today / tomorrow / on Monday]": "ship_day",
    "[ENGINE / TRANSMISSION / PART NUMBER]": "item", "[PRODUCT LINK]": "product_link",
    "[DATE / WITHIN X BUSINESS DAYS]": "date_or_days",
}
BRACES = set(SLOTS.values()) | {"days", "client_name", "manager_name", "имя", "номер_заказа"}
UNFILLED = re.compile("|".join(map(re.escape, SLOTS)) + r"|\{\s*(?:" +
                      "|".join(map(re.escape, sorted(BRACES))) + r")\s*\}", re.I)
BRACKET = re.compile(r"\[[^\]\n]+\]")
REPEATS = {"T24": 1, "T39": 2, "T40": 1, "order_warning_market": 1, "order_warning_rhd": 1,
           "order_partial": 2}
DAYS = {"on " + day for day in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")}


def has_unfilled(*texts):
    return any(UNFILLED.search(value) for value in texts if value)


def catalog_list_layout(body):
    lines = [line for line in body.splitlines() if line.strip()]
    links = "[PRODUCT LINK]" in lines
    if links:
        index = lines.index("[PRODUCT LINK]")
        if (index == 0 or not lines[index - 1].startswith("•") or any(
            row.startswith("•") for row in lines[:index - 1]
        ) or lines.count("[PRODUCT LINK]") != 1):
            raise ValueError("T61: поместите [PRODUCT LINK] под первой строкой списка")
        lines.pop(index)
    indices = [i for i, line in enumerate(lines) if line.startswith("•")]
    if len(indices) != 6 or indices != list(range(indices[0], indices[0] + 6)):
        raise ValueError("T61 должен содержать подряд шесть строк списка с символом •, по одной для каждого вида")
    start = indices[0]
    intro, rows, phrases = lines[:start], lines[start:start + 6], lines[start + 6:]
    if links and len(phrases) != 7:
        raise ValueError("После списка T61 нужны шесть фраз и вариант для заказа по ссылкам")
    if not links and len(phrases) != 6:
        raise ValueError("После списка T61 нужны шесть фраз, каждая на отдельной строке")
    for i, line in enumerate(rows):
        expected = ["[PART NUMBER]", "[DESCRIPTION]", "[PRICE]"] if i < 4 else ["[PART NUMBER]"]
        if i == 1:
            expected = ["[PART NUMBER]", "[DESCRIPTION]"]
        if sorted(BRACKET.findall(line)) != sorted(expected):
            raise ValueError(f"T61, строка {i + 1}: нужны метки " + ", ".join(expected))
    if any(BRACKET.search(line) for line in intro + phrases):
        raise ValueError("Метки T61 разрешены только в строках списка")
    return intro, rows, phrases


def layout(code, body):
    """Describe scalar slots and each independent repeated list in source order."""
    if code == "T61":
        catalog_list_layout(body)
    fields, groups = [], []
    previous = None
    for line in body.splitlines():
        tags = BRACKET.findall(line)
        if any(tag not in SLOTS for tag in tags):
            raise ValueError("В тексте есть неизвестная метка")
        keys = list(dict.fromkeys(SLOTS[tag] for tag in tags))
        if code in REPEATS and line.startswith("•") and keys:
            if previous != line:
                groups.append(keys)
            previous = line
        else:
            previous = None
            fields.extend(keys)
    if len(groups) != REPEATS.get(code, 0):
        raise ValueError("Проверьте строки списка позиций")
    if code in {"order_processing", "order_partial", "order_ready"} and (
        fields != ["order_no"] or any(group != ["part_no", "description"] for group in groups)
    ):
        raise ValueError("Сохраните номер заказа и метки позиций в каждой группе")
    if code.startswith("order_warning_") and (
        fields != ["order_no"] or groups != [["part_no", "description"]]
        or len(body.strip().split("\n\n")) < 6
    ):
        raise ValueError("Сохраните номер заказа, список деталей и абзацы предупреждения")
    return {"fields": list(dict.fromkeys(fields)), "groups": groups}


def value_for(key, values):
    def field(name):
        return str(values.get(name, "")).strip()

    if key == "date_or_days":
        date, days = field("date"), field("days")
        if bool(date) == bool(days) or (days and not re.fullmatch(r"[1-9][0-9]*", days)):
            raise ValueError("Укажите дату или число рабочих дней")
        return "on " + date if date else f"within {days} business days"
    value = field(key)
    if not value or UNFILLED.search(value) or any(c in value for c in "\n\r"):
        raise ValueError(f"Заполните поле {key}")
    if key == "order_no":
        value = display_number(value)
        if not value or "##" in value:
            raise ValueError(f"Заполните поле {key}")
    if key == "invoice_id" and not re.fullmatch(r"[a-zA-Z0-9-]{1,40}", value):
        raise ValueError("Номер счёта — до 40 латинских букв, цифр или дефисов")
    if key == "amount" and not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
        raise ValueError("Укажите сумму в USD, дробную часть отделите точкой")
    if key == "qty" and not re.fullmatch(r"[1-9][0-9]*", value):
        raise ValueError("Количество должно быть целым положительным числом")
    if key == "ship_day" and value not in {"today", "tomorrow"} | DAYS:
        raise ValueError("Выберите день отправки")
    if key == "product_link" and (urlsplit(value).scheme not in {"http", "https"} or not urlsplit(value).netloc):
        raise ValueError("Укажите полный адрес карточки товара")
    return value


def already_signed(body, sender_name):
    tail = " ".join(body.rstrip().splitlines()[-3:])
    return bool(re.search(r"\bbest\s+regards\b", tail, re.I) and (
            (sender_name and sender_name.casefold() in tail.casefold())
            or "crdi.online" in tail.casefold()))


def signed_template(body, sender_name):
    if already_signed(body, sender_name):
        return body
    # Keep every character of the rendered or translated body, including trailing whitespace.
    separator = "" if body.endswith("\n\n") else "\n" if body.endswith("\n") else "\n\n"
    return f"{body}{separator}Best regards, {sender_name} CRDI.ONLINE\n"


def render(code, body, values, groups, customer_name="", sender_name=""):
    if code == "T19" and "[SHIP DATE]" in body:
        if not values.get("carrier"):
            body = body.replace(" by [CARRIER]", "").replace("Track your parcel: [TRACKING LINK]\n\n", "")
        if not values.get("ship_date"):
            body = body.replace("was shipped on [SHIP DATE]", "has been shipped")
    spec = layout(code, body)
    if len(groups) != len(spec["groups"]) or any(
        not group and not (code == "order_partial" and i == 0) for i, group in enumerate(groups)
    ):
        raise ValueError("Добавьте хотя бы одну позицию в каждый список")
    def fill(line, fields):
        if not fields.get("description"):
            line = re.sub(r"[^\S\n]*—[^\S\n]*\[DESCRIPTION\]", "", line)
        def substitute(match):
            value = value_for(SLOTS[match[0]], fields)
            if code in {"T34", "T38"} and match[0] == "[PART NUMBER]" and line[:match.start()].endswith("?q="):
                return quote(value, safe="")
            return value
        return BRACKET.sub(substitute, line)

    lines, group_index, previous = [], 0, None
    for line in body.splitlines(keepends=True):
        if code in REPEATS and line.startswith("•") and BRACKET.search(line):
            if line != previous:
                # A shipment can have units received without a single complete line.
                if not groups[group_index]:
                    lines.append("—\n")
                lines.extend(fill(line, row) for row in groups[group_index])
                group_index += 1
            previous = line
        else:
            lines.append(fill(line, values))
            previous = None
    result = "".join(lines)
    if customer_name and result.startswith("Hello!"):
        result = "Hello " + customer_name + "!" + result[len("Hello!"):]
    if sender_name:
        result = signed_template(result, sender_name)
    if UNFILLED.search(result):
        raise ValueError("В тексте осталась незаполненная метка")
    return result


def import_templates(db):
    # The migration and manual repeat imports share the same transaction lock.
    db.execute(text("SELECT pg_advisory_xact_lock(734061)"))
    existing = set(db.scalars(select(QuickReply.template_code).where(QuickReply.template_code.is_not(None))))
    added = 0
    for record in json.loads(SEED.read_text(encoding="utf-8")):
        code = record["code"]
        if code in existing:
            continue
        layout(code, record["body"])
        row = QuickReply(template_code=code, title=record["title"], body=record["body"], version=1)
        db.add(row)
        db.flush()
        db.add(QuickReplyRevision(reply_id=row.id, version=1, snapshot=record))
        added += 1
    db.flush()
    return added
