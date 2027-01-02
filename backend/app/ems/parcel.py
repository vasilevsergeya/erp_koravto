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


class Exporter(Sender):
    registration: str = Field(min_length=1, max_length=25, pattern=r"^[a-zA-Z0-9 ./-]+$")


class Line(Input):
    part: str
    description: str = ""
    qty: int = Field(strict=True, ge=1, le=9999999)
    cents: int = Field(strict=True, ge=0, le=999999999)
    # Net grams for the entire line, rounded only after multiplying by quantity.
    grams: int = Field(default=0, strict=True, ge=0, le=9999999)
    hs: str = ""
    origin: str = ""

    @property
    def product_ids(self) -> dict[str, str]:
        # Derived from the 1C part number verified at issue time. Preserve
        # punctuation, case, and leading zeroes, including on repeat lines.
        return {"mpid": self.part, "nspid": self.part, "spid": "NA"}


MAX_ITEMS = 30
HS_PATTERN = r"[0-9]{6,10}"
CONTENTS_PATTERN = r"(?=.*[A-Za-z])[A-Za-z0-9 .,/()\-]+"


def shipping_description(value: str, *, submitted: bool = False) -> str:
    """Prepare a product name before serialization, never a whole JSON string."""
    # Keep this in sync with ShippingFields.tsx. A symbol alone must not
    # introduce the first Latin letter (e.g. "&" becoming a valid "AND").
    name = re.sub(r"&amp;", "&", value, flags=re.ASCII | re.I)
    # Keep rejecting unescaped field/row delimiters in direct API requests.
    # The form converts them before sending the JSON payload.
    if submitted and (";" in name or "=" in name):
        return value
    if not re.search("[A-Za-z]", name) or re.fullmatch(CONTENTS_PATTERN, name):
        return name
    name = name.translate(str.maketrans({
        "&": " AND ", "+": " PLUS ", "%": " PERCENT ", "×": " X ",
        "\\": "/", "[": "(", "]": ")", ";": ",", "=": " EQUALS ",
    }))
    name = re.sub(r"[‐‑‒–—−]", "-", name)
    # Replace punctuation with word boundaries. Never drop non-Latin words.
    name = re.sub(r"""[\x00-\x1f!"#$'*:<>?@^_\x60{|}~\x7f«»‘’“”…•]""", " ", name)
    return re.sub(r" +,", ",", " ".join(name.split()))


class ShippingOptions(Input):
    service: Literal["31", "32"]
    category: Literal["Sample", "Merchandise"] = "Sample"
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

    def for_shipping(self):
        """Create a copy for validation, carrier requests and the document snapshot."""
        lines = []
        for line in self.items:
            name = shipping_description(line.description, submitted=True)
            # Keep the original invalid input for correction. Never truncate a name.
            if name != line.description and len(name) <= 70:
                line = line.model_copy(update={"description": name})
            lines.append(line)
        return self.model_copy(update={"items": lines})

    @property
    def total(self):
        return sum(i.cents for i in self.items)

    @property
    def net(self):
        return sum(i.grams for i in self.items)

    @property
    def quantity(self):
        return sum(i.qty for i in self.items)


def usd(cents):
    return f"{cents // 100}.{cents % 100:02d}"


def korean_phone(number):
    digits = re.sub(r"[ ().-]", "", number)
    match = re.fullmatch(r"(?:\+?82|0)(2|[1-9]\d)(\d{3,4})(\d{4})", digits)
    return ("82", *match.groups()) if match else ()


def check(problems, value, label, size, pattern=r"[a-zA-Z0-9 .,/()\-]+"):
    if not value:
        problems.append(label)
    elif len(value) > size or not re.fullmatch(pattern, value):
        problems.append(f"{label} (проверьте формат, до {size} знаков)")


def errors(p: Parcel, sender: Sender, *, pending_amounts: bool = False) -> list[str]:
    """Never infer country of manufacture or use the catalog's retail price."""
    problems = []

    for title, a in (("Отправитель", sender), ("Получатель", p.recipient)):
        for name, value, size in (
            ("имя", a.name, 35),
            ("адрес", a.street, 200),
            ("город", a.city, 50),
            ("регион", a.region, 50),
        ):
            check(problems, value, f"{title} · {name}", size)
        if a.email:
            check(problems,
                a.email,
                title + " · email",
                60,
                r"[\w.-]+@[\w.-]+\.[a-zA-Z]{2,}" if a.email.isascii() else r"(?!)",
            )
    check(problems, sender.postal, "Отправитель · индекс", 5, r"[0-9]{5}")
    for label, value in (("телефон", sender.phone), ("мобильный", sender.mobile)):
        if not korean_phone(value):
            problems.append("Отправитель · " + label + " в Корее")
    check(problems, p.country, "Страна доставки", 2, r"[A-Z]{2}")
    if p.country and p.country not in countries_by_alpha2:
        problems.append("Проверьте код страны доставки")
    if p.country == "KR":
        problems.append("Для EMS нужна международная доставка")
    if p.recipient.postal or p.country not in {"AE", "HK", "MO", "QA"}:
        check(problems, p.recipient.postal, "Получатель · индекс", 20, r"[a-zA-Z0-9 -]+")
    check(problems, p.recipient.phone, "Получатель · телефон", 40, r"\+?[0-9 ()-]{6,39}")
    if p.country == "BR":
        check(problems,
            p.tax_id,
            "CPF / CNPJ",
            18,
            r"(?:[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|[0-9]{2}\.[0-9]{3}\.[0-9]{3}/[0-9]{4}-[0-9]{2})",
        )
    elif p.country == "MX" and p.service == "32":
        check(problems, p.tax_id, "Мексика · RFC", 13, r"[a-zA-Z0-9]{12,13}")
    elif p.tax_id:
        check(problems, p.tax_id, "Налоговый номер", 25)
    if p.service == "31" and p.export_required and not p.export_number:
        problems.append("Для передачи в EMS укажите номер экспортной декларации")
    return problems + goods_errors(p, "EMS", pending_amounts=pending_amounts)


def goods_errors(
    p: Parcel, carrier: str, *, pending_amounts: bool = False, require_dimensions: bool = True,
) -> list[str]:
    problems = []
    if require_dimensions and not all([p.length, p.width, p.height]):
        problems.append("Размеры коробки в см")
    if not p.gross:
        problems.append("Укажите полный вес посылки в граммах")
    # A difference between two known weights is advisory for all carriers.
    # Preserve gross and each line's net weight in the request and documents.
    if not 1 <= len(p.items) <= MAX_ITEMS:
        problems.append(f"Для {carrier} нужно от 1 до {MAX_ITEMS} позиций. Проверьте накладную в 1С.")
    if not p.total and not pending_amounts:
        problems.append("Проверьте сумму накладной в USD")
    for pos, item in enumerate(p.items, 1):
        prefix = f"Строка {pos} · "
        check(problems, item.description, prefix + "название на английском", 70, CONTENTS_PATTERN)
        check(problems, item.part, prefix + "артикул в 1С для mpid и nspid", 70, r"(?!.*[;=&])[ -~]+")
        check(problems, item.hs, prefix + "HS-код (6–10 цифр)", 10, HS_PATTERN)
        if not item.grams:
            problems.append(prefix + "вес нетто в граммах")
        if item.origin not in countries_by_alpha2:
            problems.append(prefix + "страна производства")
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
    # R01-01 v3.0, pp. 33, 48–49. Each column has one value per line,
    # even when an SKU repeats or the quantity is greater than one.
    result.update(
        EM_gubun=";".join(p.category for _ in p.items),
        contents=";".join(i.description for i in p.items),
        number=";".join(str(i.qty) for i in p.items),
        weight=";".join(str(i.grams) for i in p.items),
        value=";".join(usd(i.cents) for i in p.items),
        hs_code=";".join(i.hs for i in p.items),
        origin=";".join(i.origin for i in p.items),
        modelno=";".join(i.part for i in p.items),
    )
    identifiers = [i.product_ids for i in p.items]
    for key in ("mpid", "nspid", "spid"):
        result[key] = ";".join(row[key] for row in identifiers)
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
