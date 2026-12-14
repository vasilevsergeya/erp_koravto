"""Shipping data shared by the Korea Post request and the printable documents."""

import re
from typing import Literal

from iso3166 import countries_by_alpha2
from pydantic import BaseModel, ConfigDict, Field


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, str_max_length=250)


class Address(Input):
    name: str = ""
    street: str = ""
    city: str = ""
    region: str = ""
    postal: str = ""
    phone: str = ""
    email: str = ""


class Sender(Address):
    mobile: str = ""


class Line(Input):
    part: str
    description: str = ""
    qty: int = Field(strict=True, ge=1, le=9999999)
    cents: int = Field(strict=True, ge=0, le=999999999)
    grams: int = Field(default=0, strict=True, ge=0, le=9999999)
    hs: str = ""
    origin: str = ""


class Parcel(Input):
    service: Literal["31", "32"]
    recipient: Address
    country: str
    tax_id: str = ""
    gross: int = Field(default=0, strict=True, ge=0, le=9999999)
    length: int = Field(default=0, strict=True, ge=0, le=9999)
    width: int = Field(default=0, strict=True, ge=0, le=9999)
    height: int = Field(default=0, strict=True, ge=0, le=9999)
    items: list[Line] = Field(max_length=100)

    @property
    def net(self):
        return sum(i.grams * i.qty for i in self.items)

    @property
    def total(self):
        return sum(i.cents for i in self.items)


def usd(cents):
    return f"{cents // 100}.{cents % 100:02d}"


def korean_phone(number):
    digits = re.sub(r"[ ().-]", "", number)
    match = re.fullmatch(r"(?:\+?82|0)(2|[1-9]\d)(\d{3,4})(\d{4})", digits)
    return ("82", *match.groups()) if match else ()


def errors(p: Parcel, sender: Sender) -> list[str]:
    """Never infer country of manufacture or use the catalog's retail price."""
    problems = []

    def check(value, label, size, pattern=r"[a-zA-Z0-9 .,/()\-]+"):
        if not value:
            problems.append(label)
        elif len(value) > size or not re.fullmatch(pattern, value):
            problems.append(f"{label} (проверьте формат, до {size} знаков)")

    for title, a in (("Отправитель", sender), ("Получатель", p.recipient)):
        for name, value, size in (
            ("имя", a.name, 35),
            ("адрес", a.street, 200),
            ("город", a.city, 50),
            ("регион", a.region, 50),
        ):
            check(value, f"{title} · {name}", size)
        if a.email:
            check(
                a.email,
                title + " · email",
                60,
                r"[\w.-]+@[\w.-]+\.[a-zA-Z]{2,}" if a.email.isascii() else r"(?!)",
            )
    check(sender.postal, "Отправитель · индекс", 5, r"[0-9]{5}")
    for label, value in (("телефон", sender.phone), ("мобильный", sender.mobile)):
        if not korean_phone(value):
            problems.append("Отправитель · " + label + " в Корее")
    check(p.country, "Страна доставки", 2, r"[A-Z]{2}")
    if p.country and p.country not in countries_by_alpha2:
        problems.append("Проверьте код страны доставки")
    if p.country == "KR":
        problems.append("Для EMS нужна международная доставка")
    if p.recipient.postal or p.country not in {"AE", "HK", "MO", "QA"}:
        check(p.recipient.postal, "Получатель · индекс", 20, r"[a-zA-Z0-9 -]+")
    check(p.recipient.phone, "Получатель · телефон", 40, r"\+?[0-9 ()-]{6,39}")
    if p.country == "BR":
        check(
            p.tax_id,
            "CPF / CNPJ",
            18,
            r"(?:[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|[0-9]{2}\.[0-9]{3}\.[0-9]{3}/[0-9]{4}-[0-9]{2})",
        )
    elif p.country == "MX" and p.service == "32":
        check(p.tax_id, "Мексика · RFC", 13, r"[a-zA-Z0-9]{12,13}")
    elif p.tax_id:
        check(p.tax_id, "Налоговый номер", 25)
    if not all([p.length, p.width, p.height]):
        problems.append("Размеры коробки в см")
    if not p.gross or p.gross < p.net:
        problems.append(f"Вес посылки с упаковкой, не менее {max(1, p.net)} г")
    if not 1 <= len(p.items) <= 30:
        problems.append("Для одной посылки допустимо от 1 до 30 товарных строк")
    for n, item in enumerate(p.items, 1):
        label = f"Строка {n} · "
        check(item.part, label + "артикул", 100, r"[A-Za-z0-9._/ -]+")
        check(item.description, label + "название на английском", 70)
        check(item.hs, label + "HS-код", 10, r"[0-9]{6,10}")
        check(item.origin, label + "страна производства", 2, r"[A-Z]{2}")
        if item.origin and item.origin not in countries_by_alpha2:
            problems.append(label + "проверьте код страны производства")
        if not item.grams:
            problems.append(label + "вес единицы в граммах")
        if not item.cents or len(usd(item.cents)) > 15:
            problems.append(label + "стоимость в USD")
    return problems


def fields(p: Parcel, sender: Sender, order_ref: str) -> dict[str, str]:
    if problems := errors(p, sender):
        raise ValueError(", ".join(problems))
    r = p.recipient
    result = {
        "premiumcd": p.service,
        "em_ee": "em",
        "countrycd": p.country,
        "totweight": str(p.gross),
        "boyn": "N",
        "orderno": order_ref,
        "sender": sender.name,
        "senderzipcode": sender.postal,
        "senderaddr1": sender.street,
        "senderaddr2": sender.city,
        "senderaddr3": sender.region,
        "senderemail": sender.email,
        "receivename": r.name,
        "receivezipcode": r.postal,
        "receiveaddr1": r.region,
        "receiveaddr2": r.city,
        "receiveaddr3": r.street,
        "receivetelno": re.sub(r"\D", "", r.phone),
        "receivemail": r.email,
        "boxlength": str(p.length),
        "boxwidth": str(p.width),
        "boxheight": str(p.height),
        "currunitcd": "USD",
    }
    for key, value in (("sendertelno", sender.phone), ("sendermobile", sender.mobile)):
        for n, chunk in enumerate(korean_phone(value), 1):
            result[key + str(n)] = chunk
    if p.tax_id:
        result["cdremark" if p.country in ("BR", "ID") else "vatdscrnno"] = p.tax_id
    lines = [
        dict(
            EM_gubun="Merchandise",
            contents=i.description,
            number=str(i.qty),
            weight=str(i.grams * i.qty),
            value=usd(i.cents),
            hs_code=i.hs,
            origin=i.origin,
            modelno=i.part,
        )
        for i in p.items
    ]
    for key in lines[0]:
        result[key] = ";".join(row[key] for row in lines)
    return {k: v for k, v in result.items() if v}
