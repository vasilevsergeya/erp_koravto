"""Shipping data shared by the Korea Post request and the printable documents."""

import re
from typing import Literal

from iso3166 import countries_by_alpha2
from pydantic import BaseModel, ConfigDict, Field, model_validator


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


EMS_CONTENTS = "CAR PARTS"
EMS_HS = "8708999000"


class Declaration(Input):
    description: str = EMS_CONTENTS
    hs: str
    qty: int
    grams: int
    cents: int
    origin: str


class ShippingOptions(Input):
    service: Literal["31", "32"]
    category: Literal["Sample", "Merchandise"] = "Sample"
    hs_code: str = Field(default=EMS_HS, pattern=r"^[0-9]{6,10}$")
    export_required: bool = Field(default=False, strict=True)
    export_number: str = Field(default="", pattern=r"^(?:[A-Za-z0-9]{14,15})?$")
    export_split: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def check_export(self):
        if (self.export_number or self.export_split) and (
            self.service != "31" or not self.export_required
        ):
            raise ValueError("Номер и разбивка нужны только для экспортной декларации EMS.")
        return self


class Parcel(ShippingOptions):
    recipient: Address
    country: str
    tax_id: str = ""
    gross: int = Field(default=0, strict=True, ge=0, le=9999999)
    length: int = Field(default=0, strict=True, ge=0, le=9999)
    width: int = Field(default=0, strict=True, ge=0, le=9999)
    height: int = Field(default=0, strict=True, ge=0, le=9999)
    items: list[Line] = Field(max_length=100)

    def options(self):
        return self.model_dump(include=set(ShippingOptions.model_fields))

    @property
    def total(self):
        return sum(i.cents for i in self.items)

    @property
    def declaration(self) -> Declaration:
        # Keep the 1C lines for revision/amount checks. Old snapshots may contain
        # catalog weights and HS codes. Neither is a source for the EMS row.
        qty = sum(i.qty for i in self.items)
        origins = {i.origin for i in self.items}
        return Declaration(
            hs=self.hs_code,
            qty=qty,
            grams=(self.gross + qty // 2) // qty if qty else 0,
            cents=self.total,
            origin=next(iter(origins)) if len(origins) == 1 else "",
        )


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
    if p.service == "31" and p.export_required and not p.export_number:
        problems.append("Для передачи в EMS укажите номер экспортной декларации")
    if not all([p.length, p.width, p.height]):
        problems.append("Размеры коробки в см")
    row = p.declaration
    if not p.gross:
        problems.append("В 1С не указан полный вес посылки")
    elif row.qty and not row.grams:
        problems.append("После деления веса на количество получается меньше одного грамма")
    if not 1 <= row.qty <= 9999999:
        problems.append("Проверьте общее количество товаров в накладной")
    if not row.cents or len(usd(row.cents)) > 15:
        problems.append("Проверьте сумму накладной в USD")
    if len({item.origin for item in p.items if item.origin}) > 1:
        problems.append("В накладной разные страны производства. Проверьте состав отправки.")
    elif row.origin not in countries_by_alpha2:
        problems.append("Укажите страну производства для всей строки CAR PARTS")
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
    row = p.declaration
    result.update(
        EM_gubun=p.category,
        contents=row.description,
        number=str(row.qty),
        weight=str(row.grams),
        value=usd(row.cents),
        hs_code=row.hs,
        origin=row.origin,
    )
    # R01-01, pp. 32–34, 49. Premium accepts a document flag. Standard EMS
    # registers an existing export declaration for this single parcel.
    if p.service == "32":
        result["premiumexportyn"] = "Y" if p.export_required else "N"
    else:
        result["xprtnoyn"] = "Y" if p.export_required else "N"
        if p.export_required:
            result.update(
                xprtno1=p.export_number,
                totdivsendyn1="N" if p.export_split else "Y",
                wrapcnt1="1",
            )
    return {k: v for k, v in result.items() if v}
