"""Information-only prices for one packed invoice, independent of store checkout."""
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from xml.etree import ElementTree

import requests
from bs4 import BeautifulSoup

POST = "https://ems.epost.go.kr/"
KST = timezone(timedelta(hours=9))
pool = ThreadPoolExecutor(max_workers=9, thread_name_prefix="order-rate")
FEDEX_PACKAGING = {
    "FEDEX_ENVELOPE", "FEDEX_BOX", "FEDEX_SMALL_BOX", "FEDEX_MEDIUM_BOX",
    "FEDEX_LARGE_BOX", "FEDEX_EXTRA_LARGE_BOX", "FEDEX_10KG_BOX", "FEDEX_25KG_BOX",
    "FEDEX_PAK", "FEDEX_TUBE",
}


def issue(name, error):
    return [{"name": name, "error": error}]


def chargeable(kg, premium):
    # Korea Post's non-document calculator rounds physical and volumetric
    # weight up to the same tariff steps before taking the larger.
    step = Decimal("0.5")
    if kg >= (20 if premium else 30):
        step = Decimal(1)
    elif not premium and Decimal("0.5") < kg <= Decimal("1.75"):
        step = Decimal("0.25")
    return (kg / step).to_integral_value(rounding=ROUND_CEILING) * step


def post_form(method, data):
    response = requests.post(POST + method, data=data, timeout=(4, 9), allow_redirects=False)
    if response.status_code != 200 or len(response.content) > 250000:
        raise ValueError("Korea Post unavailable")
    return response.content


def suspended(country, premium):
    raw = post_form("front.EmsDeliveryNoticeCountry.postal", {"emsgb": "5" if premium else "1"})
    if b"<!" in raw.upper().replace(b"<![CDATA[", b""):
        raise ValueError("Invalid notice")
    root = ElementTree.fromstring(raw)
    if root.tag != "xsync" or any(not row.findtext("arrivnationcd") for row in root):
        raise ValueError("Unknown notice format")
    return any(row.findtext("arrivnationcd") == country and row.findtext("stopyn") == "Y"
               for row in root)


def ems(parcel, premium):
    name = "EMS Premium" if premium else "EMS"
    code = "02" if premium else "01"
    country = parcel["country"]
    length, width, height = sorted(map(Decimal, parcel["cm"]), reverse=True)
    kg = Decimal(parcel["kg"])
    volume = chargeable(length * width * height / 6000, premium)
    grams = int(max(chargeable(kg, premium), volume) * 1000)
    if grams > (70000 if premium else 30000):
        return issue(name, "Расчётный вес превышает лимит услуги.")
    if suspended(country, premium):
        return issue(name, "Приём в эту страну приостановлен.")
    raw = post_form("front.EmsDeliveryDelivery09.postal", {
        "cmd": "compute", "langtype": "en", "emsgubun": code, "nation": country,
        "paper": "N", "insurYn": "N", "frnTranspPartyDivCd": "1",
        "realWght": str(kg), "vlength": str(length), "vwidth": str(width),
        "vheight": str(height), "cal_weight": str(volume), "weight": str(grams),
    })
    html = raw.decode("utf-8")
    page = BeautifulSoup(html, "html.parser")
    chosen = page.select_one("select[name=nation] option[selected]")
    if not chosen or chosen.get("value") != country:
        return issue(name, "Korea Post не подтвердила тариф для этой страны.")
    if (f'var emsgubun = "{code}"' not in html or
            not page.select_one('select[name=paper] option[value=N][selected]')):
        raise ValueError("Unexpected postal service")
    limit = re.search(r"maxwgt\s*=\s*'(\d+)'", html)
    size = re.search(r"Length<=\s*([\d.]+)m\s*,\s*Length\+Girth<=\s*([\d.]+)m", html, re.I)
    if not limit or not size:
        return issue(name, "Не удалось проверить ограничения по весу и габаритам.")
    if grams > int(limit[1]):
        return issue(name, f"Для этой страны расчётный вес ограничен {int(limit[1])/1000:g} кг.")
    side, girth = [Decimal(n) * 100 for n in size.groups()]
    if length > side or length + 2 * (width + height) > girth:
        return issue(name, f"Лимиты для этой страны — длина {side:g} см, длина с обхватом {girth:g} см.")
    cells = {}
    for header in page.find_all("th"):
        cell = header.find_next_sibling("td")
        if cell:
            cells[header.get_text(strip=True)] = cell.get_text(" ", strip=True)
    price = re.match(r"^([0-9,]+)\s*won\b", cells.get("Total Price", ""), re.I)
    if not price or (total := int(price[1].replace(",", ""))) <= 0:
        return issue(name, "Korea Post не вернула стоимость для этой посылки.")
    # Registration uses 31/32, distinct from the calculator's 01/02.
    option = {"name": name, "service": "32" if premium else "31",
              "amount": str(total), "currency": "KRW"}
    days = re.match(r"^(?:(\d+)\s*[-~]\s*)?(\d+)\s*days?\b",
                    cells.get("Expected delivery days", ""), re.I)
    if days and 0 < int(days[2]) and int(days[1] or 0) <= int(days[2]):
        # A zero lower bound indicates an upper bound only.
        option.update(days_min=int(days[1] or days[2]), days_max=int(days[2]))
    return [option]


def transit_days(payload):
    """Some services give only a transit duration, without a calendar commitment."""
    days = ["ONE", "TWO", "THREE", "FOUR", "FIVE", "SIX", "SEVEN", "EIGHT", "NINE",
            "TEN", "ELEVEN", "TWELVE", "THIRTEEN", "FOURTEEN", "FIFTEEN",
            "SIXTEEN", "SEVENTEEN", "EIGHTEEN", "NINETEEN", "TWENTY"]
    result = {}
    for reply in payload["output"]["rateReplyDetails"]:
        if not isinstance(reply, dict):
            continue
        service = reply.get("serviceType")
        for field in ("operationalDetail", "commit"):
            detail = reply.get(field)
            if not isinstance(detail, dict):
                continue
            value = detail.get("transitTime") or detail.get("transitDays")
            if isinstance(value, dict):
                value = value.get("value")
            word = str(value).removesuffix("_DAYS").removesuffix("_DAY")
            if word in days:
                result[service] = days.index(word) + 1
            elif word.isdigit() and len(word) <= 2 and int(word) > 0:
                result[service] = int(word)
    return result


def fedex(parcel, cfg, partner):
    import shipping

    country = parcel["country"]
    postal, city, region = parcel["postal"], parcel["city"], parcel["region"].upper()
    missing = []
    if not city:
        missing.append("город")
    if not postal and country not in shipping.NO_POSTAL:
        missing.append("индекс")
    if country in ("US", "CA") and not re.fullmatch("[A-Z]{2}", region):
        missing.append("двухбуквенный код штата или провинции")
    if not parcel["quantity"] or Decimal(parcel["value"]) <= 0:
        missing.append("количество и сумма товаров")
    if missing:
        return issue("FedEx", "Проверьте в 1С — " + ", ".join(missing) + ".")
    to = {"countryCode": country, "city": city, "residential": True}
    if postal:
        to["postalCode"] = postal
    if country != "AU" and re.fullmatch("[A-Z]{2}", region):
        to["stateOrProvinceCode"] = region
    origin = shipping.Address.model_validate_json(cfg["origin_json"]).fedex()
    origin.pop("streetLines", None)
    packaging = parcel.get("fedex_package_type", "YOUR_PACKAGING")
    weight = {"units": "KG", "value": float(parcel["kg"])}
    package = {"groupPackageCount": 1, "weight": weight}
    # The same parcel may carry measured sides for the parallel Korea Post quotes.
    if packaging == "YOUR_PACKAGING":
        sides = [int(Decimal(n).to_integral_value(rounding=ROUND_CEILING)) for n in parcel["cm"]]
        if len(sides) != 3 or min(sides) <= 0:
            return issue("FedEx", "Укажите три размера посылки в 1С.")
        package["dimensions"] = dict(units="CM", length=sides[0], width=sides[1], height=sides[2])
    elif packaging not in FEDEX_PACKAGING:
        return issue("FedEx", "Проверьте тип упаковки FedEx в 1С.")
    shipment = {
        "shipper": {"address": origin}, "recipient": {"address": to},
        "shipDateStamp": datetime.now(KST).date().isoformat(),
        "pickupType": cfg["pickup_type"], "packagingType": packaging,
        "rateRequestType": ["ACCOUNT", "PREFERRED"], "preferredCurrency": "USD",
        "totalPackageCount": 1,
        "requestedPackageLineItems": [package],
    }
    # A transport-only quote does not need a customs value. Never attach a
    # currency to an amount whose denomination has not been confirmed.
    if country != origin["countryCode"] and parcel.get("currency"):
        shipment["customsClearanceDetail"] = {"commodities": [{
            "description": "Automotive parts", "quantity": parcel["quantity"],
            "quantityUnits": "PCS", "weight": weight,
            "customsValue": {"amount": float(parcel["value"]), "currency": parcel["currency"]},
        }]}
    response = requests.post(
        shipping._base_url(cfg) + "/rate/v1/rates/quotes",
        headers={"Authorization": "Bearer " + shipping._token(cfg), "X-locale": "en_US"},
        json={"accountNumber": {"value": cfg["account_number"]},
              "rateRequestControlParameters": {"returnTransitTimes": True},
              "requestedShipment": shipment}, timeout=(4, 12), allow_redirects=False)
    if response.status_code == 401:
        with shipping._token_lock:
            shipping._tokens.clear()
    if response.status_code in (400, 422):
        return issue("FedEx", "Тарифов нет. Проверьте город, индекс, регион и габариты в 1С.")
    response.raise_for_status()
    payload = response.json()
    try:
        options = shipping.parse_rates(payload, "USD", partner["exchange_rate"])
    except shipping.ShippingError:
        return issue("FedEx", "Нет доступных тарифов для этой посылки.")
    try:
        # Keep the account charge and the carrier's USD quote when both exist.
        won = {o["service_code"]: o["source_amount"]
               for o in shipping.parse_rates(payload, "KRW", "1")
               if Decimal(o["source_amount"]) > 0}
    except shipping.ShippingError:
        won = {}
    durations = transit_days(payload)
    return [
        {"name": o["service_name"] if "fedex" in o["service_name"].lower()
         else "FedEx " + o["service_name"],
         "service": o["service_code"],
         "amount": won.get(o["service_code"], o["source_amount"]),
         "currency": "KRW" if o["service_code"] in won else o["source_currency"],
         "usd": o["amount"] if o["source_currency"] == "USD" else None,
         "delivery_date": o.get("carrier_delivery_date"),
         "days_min": durations.get(o["service_code"]), "days_max": durations.get(o["service_code"])}
        for o in options if Decimal(o["source_amount"]) > 0
    ] or issue("FedEx", "Тарифы не получены.")


def estimate(parcel, settings):
    partner = settings["partner"]
    jobs = [("FedEx", pool.submit(fedex, parcel, settings["shipping"], partner))]
    if "cm" in parcel:
        jobs.extend([
            ("EMS", pool.submit(ems, parcel, False)),
            ("EMS Premium", pool.submit(ems, parcel, True)),
        ])
    rows = []
    for name, job in jobs:
        try:
            rows.extend(job.result())
        except Exception as exc:
            # One provider outage must not invalidate another provider's prices.
            logging.getLogger(__name__).warning("%s rate error: %s", name, type(exc).__name__)
            rows.extend(issue(name, "Не удалось получить тариф. Повторите расчёт."))
    if "cm" not in parcel:
        for name in ("EMS", "EMS Premium"):
            rows.extend(issue(name, "Для расчёта укажите длину, ширину и высоту в 1С."))
    if partner["currency"] == "USD":
        fx = Decimal(str(partner["exchange_rate"]))
        for row in rows:
            if row.get("currency") == "KRW" and not row.get("usd") and fx.is_finite() and fx > 0:
                row["usd"] = str((Decimal(row["amount"]) * fx).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP))
    return rows
