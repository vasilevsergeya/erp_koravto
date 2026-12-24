"""Field rules shared by the FedEx issue form and the submission checks."""

import string

from app.ems.parcel import Exporter, Parcel, Sender

_ALNUM = string.ascii_letters + string.digits
_LOCATION = _ALNUM + " .,/'#&+()-"
_PHONE = string.digits + " +().-"
_TAX = _ALNUM + " ./-"
ADDRESS_CHARS = {
    "name": _LOCATION, "street": _LOCATION, "city": _LOCATION, "region": _LOCATION,
    "postal": _ALNUM + " -", "phone": _PHONE, "mobile": _PHONE,
    "email": _ALNUM + "@.!#$%&'*+/=?^_`{|}~-", "tax_id": _TAX, "registration": _TAX,
    "country": string.ascii_letters, "region_code": string.ascii_letters, "sender_postal": string.digits,
}
_LABELS = {
    "name": "имя или компания", "street": "адрес", "city": "город", "region": "регион",
    "postal": "индекс", "phone": "телефон", "mobile": "мобильный", "email": "email",
    "tax_id": "налоговый номер", "registration": "регистрационный номер", "country": "код страны",
}


class FedexExporter(Exporter):
    # Return an invalid registration for correction in the profile. Check it before issue.
    registration: str


def street_lines(value: str, *, keep_overflow: bool = False) -> list[str]:
    """Wrap merged legacy and exporter addresses. Leave overflow visible on line 3."""
    lines = []
    for line in value.replace("\r\n", "\n").split("\n"):
        line = line.strip(" ")
        while len(line) > 35 and not (keep_overflow and len(lines) >= 2):
            end = line.rfind(" ", 0, 36)
            if end <= 0:
                end = 35
            lines.append(line[:end].rstrip(" "))
            line = line[end:].lstrip(" ")
        if line:
            lines.append(line)
    if len(lines) > 3 and "\n" in value and value.count("\n") < 3:
        merged = " ".join(part.strip(" ") for part in value.replace("\r\n", "\n").split("\n"))
        return street_lines(merged, keep_overflow=keep_overflow)
    return lines


def form_street(parts: list[str], merged: str) -> str:
    # Preserve 1C positions (including an empty middle line) and every character
    # of an overlong line so the manager can decide where to split it.
    if any(parts):
        lines = [s for part in parts for s in part.replace("\r\n", "\n").split("\n")]
    else:
        lines = street_lines(merged, keep_overflow=True)
    if len(lines) > 3:
        lines = [*lines[:2], " ".join(lines[2:])]
    return "\n".join(lines)


def address_problems(p: Parcel, sender: Sender) -> list[str]:
    problems = []
    for title, address in (("Отправитель", sender), ("Получатель", p.recipient)):
        fields = address.model_dump()
        if address is p.recipient:
            fields.update(country=p.country, tax_id=p.tax_id)
        for key, value in fields.items():
            rule = key
            if key == "region" and address is p.recipient and p.country in {"US", "CA"}:
                rule = "region_code"
            if key == "postal" and address is sender:
                rule = "sender_postal"
            if key == "street":
                value = value.replace("\r\n", "\n").replace("\n", "")
            if any(char not in ADDRESS_CHARS[rule] for char in value):
                problems.append(f"{title} · {_LABELS[key]} · недопустимые символы для FedEx")
        lines = (street_lines(address.street) if address is sender
                 else address.street.replace("\r\n", "\n").split("\n"))
        if not address.street.strip() or len(lines) > 3:
            problems.append(title + " · укажите адрес в пределах трёх строк по 35 знаков")
        for i, line in enumerate(lines, 1):
            if len(line) > 35:
                problems.append(f"{title} · адрес {i} · {len(line)} знаков, допустимо до 35")
    if isinstance(sender, Exporter) and not 1 <= len(sender.registration) <= 25:
        problems.append("Отправитель · проверьте регистрационный номер")
    return problems
