"""One international FedEx Express package with the same goods as EMS."""

import base64
import re
import textwrap
from decimal import Decimal
from typing import Literal
from uuid import UUID

from iso3166 import countries_by_alpha2
from pydantic import Field, field_validator

from app.ems import valuation
from app.ems.customs import Customs, CustomsRow, unit_prices
from app.ems.parcel import Address, Exporter, Input, Line, Parcel, Sender, check, goods_errors
from app.ems.valuation import Mode
from app.fedex.packaging import FedexPackaging

SERVICES = {
    "FEDEX_INTERNATIONAL_PRIORITY": "FedEx International Priority",
    "FEDEX_INTERNATIONAL_PRIORITY_EXPRESS": "FedEx International Priority Express",
    "INTERNATIONAL_ECONOMY": "FedEx International Economy",
}

# FedEx Ship API v1, customsClearanceDetail.commercialInvoice.shipmentPurpose.
# These codes are independent of the two Korea Post content categories.
SHIPMENT_PURPOSES = {
    "SAMPLE": "Образец",
    "SOLD": "Продажа",
    "NOT_SOLD": "Без продажи",
    "GIFT": "Подарок",
    "REPAIR_AND_RETURN": "Ремонт и возврат",
    "PERSONAL_EFFECTS": "Личные вещи",
}

EU27 = frozenset("AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE".split())


def identifiers(row, position: int) -> dict[str, str]:
    # kind is often the internal 1C key, e.g. 000000001 for MOBS.
    kind = row.kind_name.strip().upper()
    if not kind and re.fullmatch(r"[A-Za-z][A-Za-z0-9]{3}", row.kind):
        kind = row.kind.upper()
    if not row.part or not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]*", kind):
        raise ValueError(f"Строка {position}. Проверьте артикул и тип товара в 1С для SKU FedEx.")
    return _product_ids(row.part, kind)


def _product_ids(part: str, kind: str) -> dict[str, str]:
    return {"mpid": f"{part}_{kind}", "nspid": part, "spid": "NO"}


def shipment_ids(
    p: Parcel, original: list[dict[str, str] | None], customs: Customs | None,
) -> list[dict[str, str]]:
    refs = customs.rows if customs else [CustomsRow(source_index=i) for i in range(len(p.items))]
    result = []
    for pos, (item, ref) in enumerate(zip(p.items, refs, strict=True), 1):
        if ref.source_index is not None:
            ids = original[ref.source_index]
            if ids is None:
                raise ValueError(f"Строка {pos}. Проверьте артикул и тип товара в 1С для SKU FedEx.")
            result.append(ids)
        elif ref.kind:
            result.append(_product_ids(item.part, ref.kind))
        else:
            raise ValueError(f"Строка {pos}. Укажите тип добавленного товара для SKU FedEx.")
    return result


def eu_pid_details(p: Parcel) -> bool:
    if p.country not in EU27:
        return False
    # Monetary values in the shipment are USD cents, not EUR. When a quote
    # is unavailable, still supply the identifiers for EU customs.
    quote = valuation.rate("EUR")
    return quote is None or p.total * quote[1] <= 15000


# FedEx Commercial Invoice Country List, checked 2026-12-21.
# https://www.fedex.com/content/dam/fedex/us-united-states/services/Commercial_Invoice_Country_List.pdf
# KR supports generation on export. Use "FedEx Document Supported" on import,
# independently of paperless/EWO availability. Group by mandatory elements.
_SIGNATURE_AND_LETTERHEAD = {
    "AW", "BB", "BM", "BQ", "BS", "CO", "CW", "DZ", "EC", "FJ", "GD", "GP",
    "GR", "KY", "LC", "ME", "MF", "RE", "SV", "TL", "VE", "ZA", "ZW",
}
_SIGNATURE_ONLY = {"AL", "AN", "LY", "NC", "NP", "SX", "SZ"}
_LETTERHEAD_ONLY = {"GI"}


def manual_invoice_requirements(country: str) -> dict[str, bool] | None:
    code = country.strip().upper()
    both = code in _SIGNATURE_AND_LETTERHEAD
    signature = both or code in _SIGNATURE_ONLY
    letterhead = both or code in _LETTERHEAD_ONLY
    if signature or letterhead:
        return {"signature": signature, "letterhead": letterhead}
    return None


class Package(Input):
    recipient: Address
    country: str
    tax_id: str = ""
    gross: int = Field(strict=True, ge=0, le=9999999)
    length: int = Field(strict=True, ge=0, le=9999)
    width: int = Field(strict=True, ge=0, le=9999)
    height: int = Field(strict=True, ge=0, le=9999)
    items: list[Line] = Field(max_length=100)

    def as_parcel(self):
        return Parcel(service="31", **self.model_dump())


class Issue(Input):
    customs: Customs | None = None
    include_shipping: bool = Field(default=False, strict=True)
    amount_mode: Mode | None = None
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    parcel: Package
    service: str
    duties: Literal["DDP", "DAP", "DDU"]
    invoice: Literal["ETD", "MANUAL"]
    shipment_purpose: str = "SAMPLE"
    confirm: bool = Field(strict=True)
    reissue_of: UUID | None = None
    confirm_reissue: bool = Field(default=False, strict=True)
    confirm_mismatch: bool = Field(default=False, strict=True)

    @field_validator("shipment_purpose")
    @classmethod
    def check_purpose(cls, value: str) -> str:
        if value not in SHIPMENT_PURPOSES:
            raise ValueError("Выберите цель отправления из списка FedEx.")
        return value

    @property
    def incoterms(self) -> str:
        # Older forms submit DDU for recipient-paid duties.
        return "DDP" if self.duties == "DDP" else "DAP"


def street_lines(value: str) -> list[str]:
    """Keep 1C and manually entered breaks. Wrap long lines without dropping text."""
    lines = [" ".join(line.split()) for line in value.split("\n") if line.strip()]
    wrapped = [part for line in lines for part in textwrap.wrap(line, width=35, break_on_hyphens=False)]
    if len(wrapped) > 3 and len(lines) <= 3:
        # A long 1C field can overflow even though the entire address still fits.
        wrapped = textwrap.wrap(" ".join(lines), width=35, break_on_hyphens=False)
    return wrapped


def errors(p: Parcel, sender: Sender, *, packaging: FedexPackaging | None = None):
    problems = goods_errors(p, "FedEx", require_dimensions=packaging is None)
    if p.country not in countries_by_alpha2 or p.country == "KR":
        problems.append("Проверьте страну международной доставки.")
    for title, a in (("Отправитель", sender), ("Получатель", p.recipient)):
        for field, value, size in (("имя", a.name, 70), ("город", a.city, 35)):
            check(problems, value, title + " · " + field, size, r"[ -~]+")
        if not a.street or not re.fullmatch(r"[ -~\r\n]+", a.street):
            problems.append(title + " · укажите адрес латиницей")
        elif len(street_lines(a.street)) > 3:
            problems.append(title + " · сократите адрес до трёх строк по 35 знаков")
        if not re.fullmatch(r"[0-9]{6,15}", re.sub(r"[ +().-]", "", a.phone)):
            problems.append(title + " · телефон")
        if a.email:
            check(problems, a.email, title + " · email", 80, r"[^\s@]+@[^\s@]+\.[^\s@]+")
    check(problems, sender.postal, "Отправитель · индекс", 5, r"[0-9]{5}")
    if p.country in {"US", "CA"}:
        check(problems, p.recipient.region, "Код штата или провинции", 2, "[A-Za-z]{2}")
    if p.country in {"US", "CA", "GB", "AU", "DE", "FR", "IT", "ES", "JP"} and not p.recipient.postal:
        problems.append("Укажите почтовый индекс получателя")
    if p.tax_id:
        check(problems, p.tax_id, "Налоговый номер", 25, r"[a-zA-Z0-9 ./-]+")
    return problems


def party(a, country):
    address = {"streetLines": street_lines(a.street), "city": a.city, "countryCode": country}
    if a.postal:
        address["postalCode"] = a.postal
    if re.fullmatch("[a-zA-Z]{2}", a.region) and country != "AU":
        address["stateOrProvinceCode"] = a.region.upper()
    elif a.region and country not in ("KR", "US", "CA", "AU") and a.region.lower() != a.city.lower():
        address["streetLines"] = street_lines(a.street + ", " + a.region)
        if len(address["streetLines"]) > 3:
            raise ValueError("Сократите адрес или укажите короткий код региона.")
    contact = {"personName": a.name, "phoneNumber": re.sub(r"\D", "", a.phone)}
    if a.email:
        contact["emailAddress"] = a.email
    if country == "KR":
        contact["companyName"] = a.name
    return {"contact": contact, "address": address}


def with_part_numbers(p: Parcel) -> Parcel:
    """Use one copy for the FedEx request, archive and manual invoice."""
    items = []
    for line in p.items:
        name = line.description
        if not re.search(rf"\(\s*{re.escape(line.part)}\s*\)", name, re.IGNORECASE):
            name = f"{name} ({line.part})"
        items.append(line.model_copy(update={"description": name}))
    return p.model_copy(update={"items": items})


def commodity(line, ids, eu_pid, unit: Decimal):
    amount = Decimal(line.cents) / 100
    item = {
        "description": line.description, "partNumber": line.part,
        "countryOfManufacture": line.origin, "harmonizedCode": line.hs,
        "quantity": line.qty, "quantityUnits": "PCS", "numberOfPieces": 1,
        "weight": {"units": "KG", "value": line.grams / 1000},
        "unitPrice": {"amount": float(unit), "currency": "USD"},
        "customsValue": {"amount": float(amount), "currency": "USD"},
    }
    if eu_pid:
        item["regulatoryDetails"] = [{
            "regulationCode": "EU_DE_MINIMIS", "productIdType": "SKU", "productId": ids["mpid"],
            "details": {
                "merchantProductId": ids["mpid"],
                "nonStandardManufacturerProductId": ids["nspid"],
                "standardManufacturerProductId": ids["spid"],
            },
        }]
    return item


def shipment(p: Parcel, sender: Exporter, options: Issue, reference, invoice_no, stamp, product_ids,
             *, shipping_cents: int | None = None, packaging: FedexPackaging | None = None):
    if options.include_shipping != (shipping_cents is not None):
        raise ValueError("Проверьте стоимость доставки для инвойса.")
    recipient = party(p.recipient, p.country)
    if p.tax_id:
        recipient["tins"] = [{"number": p.tax_id, "tinType": "PERSONAL_NATIONAL"}]
    shipper = party(sender, "KR")
    shipper["tins"] = [{"number": sender.registration, "tinType": "BUSINESS_NATIONAL"}]
    eu_pid = eu_pid_details(p)
    comments = [f"Shipper/Exporter: {sender.name}, REG NO: {sender.registration}"]
    if not eu_pid:
        # The EU regulation code does not apply worldwide. Send line references
        # as invoice comments without changing the product descriptions.
        comments.extend(
            f"{pos}. M-PID{ids['mpid']} NS-PID{ids['nspid']} S-PID{ids['spid']}"
            for pos, ids in enumerate(product_ids, 1)
        )
    request = {
        "shipper": shipper, "recipients": [recipient],
        "serviceType": options.service, "packagingType": packaging.code if packaging else "YOUR_PACKAGING",
        "shipDateStamp": stamp,
        "shippingChargesPayment": {"paymentType": "SENDER"},
        "labelSpecification": {
            "imageType": "PDF", "labelStockType": "PAPER_85X11_TOP_HALF_LABEL",
            "labelFormatType": "COMMON2D",
        },
        "totalPackageCount": 1,
        "requestedPackageLineItems": [{
            "sequenceNumber": 1, "groupPackageCount": 1,
            "weight": {"units": "KG", "value": p.gross / 1000},
            "customerReferences": [{"customerReferenceType": "CUSTOMER_REFERENCE", "value": reference}],
        }],
        "customsClearanceDetail": {
            "isDocumentOnly": False,
            "dutiesPayment": {"paymentType": "SENDER" if options.incoterms == "DDP" else "RECIPIENT"},
            "commercialInvoice": {
                "shipmentPurpose": options.shipment_purpose,
                "termsOfSale": options.incoterms, "comments": comments,
                "customerReferences": [{"customerReferenceType": "INVOICE_NUMBER", "value": invoice_no}],
            },
            "commodities": [
                commodity(item, ids, eu_pid, unit)
                for item, ids, unit in zip(p.items, product_ids, unit_prices(p, options.customs), strict=True)
            ],
            "totalCustomsValue": {"amount": p.total / 100, "currency": "USD"},
        },
    }
    if not packaging:
        request["requestedPackageLineItems"][0]["dimensions"] = {
            "units": "CM", "length": p.length, "width": p.width, "height": p.height,
        }
    if shipping_cents is not None:
        # Freight is a separate invoice charge. totalCustomsValue sums commodities only.
        request["customsClearanceDetail"]["commercialInvoice"]["freightCharge"] = {
            "amount": shipping_cents / 100, "currency": "USD",
        }
    if options.invoice == "ETD":
        request["shipmentSpecialServices"] = {
            "specialServiceTypes": ["ELECTRONIC_TRADE_DOCUMENTS"],
            "etdDetail": {"requestedDocumentTypes": ["COMMERCIAL_INVOICE"]},
        }
        request["shippingDocumentSpecification"] = {
            "shippingDocumentTypes": ["COMMERCIAL_INVOICE"],
            "commercialInvoiceDetail": {
                "documentFormat": {"docType": "PDF", "stockType": "PAPER_LETTER"}
            },
        }
    return request


def pdf_bytes(encoded):
    if not isinstance(encoded, str) or len(encoded) > 12_000_000:
        raise ValueError
    data = base64.b64decode(encoded, validate=True)
    if not data.startswith(b"%PDF-") or b"%%EOF" not in data[-1024:]:
        raise ValueError
    return data


def shipment_charge(transaction: dict) -> dict[str, str]:
    """Optional carrier price for one package. Never use customs freight or a list price."""
    completed = transaction.get("completedShipmentDetail")
    rating = completed.get("shipmentRating") if isinstance(completed, dict) else None
    rating = rating if isinstance(rating, dict) else {}
    rates = rating.get("shipmentRateDetails") or []
    actual = rating.get("actualRateType")
    if not isinstance(rates, list):
        return {}
    for row in rates:
        if not isinstance(row, dict):
            continue
        kind = row.get("rateType")
        if actual and kind != actual:
            continue
        if kind and not str(kind).startswith(("PAYOR_ACCOUNT", "ACCOUNT")):
            continue
        if not kind and len(rates) > 1:
            continue
        charge = _charge(row.get("totalNetCharge"), row.get("currency"))
        if charge:
            return charge
    # receipt() has already validated that the shipment has exactly one piece.
    if not rates and not actual:
        pieces = transaction.get("pieceResponses")
        if isinstance(pieces, list) and len(pieces) == 1 and isinstance(pieces[0], dict):
            return _charge(pieces[0].get("netChargeAmount"), pieces[0].get("currency"))
    return {}


def _charge(value, currency) -> dict[str, str]:
    if isinstance(value, dict):
        currency = value.get("currency", currency)
        value = value.get("amount")
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
        return {}
    if not isinstance(value, (int, float, str, Decimal)) or not re.fullmatch(
        r"[0-9]{1,12}(?:\.[0-9]{1,4})?", str(value)
    ):
        return {}
    return {currency: str(value)} if Decimal(str(value)) > 0 else {}


def receipt(result, previous, service):
    transaction, = result["output"]["transactionShipments"]
    piece, = transaction["pieceResponses"]
    track = transaction.get("masterTrackingNumber") or piece["trackingNumber"]
    if (not re.fullmatch(r"[0-9]{12}", track) or track in previous
            or piece.get("trackingNumber", track) != track
            or transaction.get("serviceType", service) != service):
        raise ValueError
    files = {}
    for document in piece.get("packageDocuments", []) + (transaction.get("shipmentDocuments") or []):
        kind = document.get("contentType")
        if kind in ("LABEL", "COMMERCIAL_INVOICE"):
            key = "label" if kind == "LABEL" else "invoice"
            value = document.get("encodedLabel") or document.get("encodedDocument")
            if value:
                try:
                    pdf_bytes(value)
                except ValueError:
                    continue
                files.setdefault(key, value)
    codes = []
    for alert in (transaction.get("alerts") or []) + (result["output"].get("alerts") or []):
        code = str(alert.get("code", ""))
        if re.fullmatch(r"[A-Z0-9._-]{1,90}", code):
            codes.append(code)
    return track, files, codes
