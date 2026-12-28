"""Internal-only adapter to the pinned korean.parts carrier and payment libraries."""

import json
import re
import sqlite3
import time
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException
from pydantic import ValidationError

from fedex_etd import apply_invoice_images

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


def settings():
    try:
        return json.loads(Path("/provider/provider.json").read_text())
    except (OSError, ValueError):
        raise HTTPException(503, "Provider configuration unavailable") from None


@app.get("/health")
def health():
    from importlib import import_module

    settings()
    for module in ("packing_service", "payments"):
        import_module(module)
    return {"ok": True}


@app.get("/destinations")
def destinations():
    from shipping import NO_POSTAL, STATE_REQUIRED
    from shipping_destinations import checkout_country_codes

    return dict(
        countries=checkout_country_codes(),
        no_postal=sorted(NO_POSTAL),
        states=sorted(STATE_REQUIRED),
    )


@app.post("/rates")
def rates(data: dict):
    from ddp_checkout import quote_duties
    from packing_service import public_packing, quote_packed
    from shipping import RecipientAddress, ShippingError
    from shipping_destinations import checkout_country_codes

    cfg = settings()
    try:
        address = RecipientAddress.model_validate(data["address"])
    except ValidationError:
        raise HTTPException(
            422,
            "Check the country, postal code and state. Enter the address in English.",
        ) from None
    if address.country_code not in checkout_country_codes():
        raise HTTPException(422, "FedEx does not serve this destination")
    items, packages = [], []
    for line in data["items"]:
        ident = line["kind"] + ":" + line["number"]
        items.append(
            dict(
                product_id=ident,
                part_number=line["number"],
                title=line["name"],
                quantity=line["qty"],
                price=str(Decimal(line["price"]) / 100),
            )
        )
        packages.append(
            dict(
                product_id=ident,
                net_weight_kg=line["weight"],
                dimensions_cm={k: line[k] for k in ("length", "width", "height")},
            )
        )
    with sqlite3.connect("/tmp/packing.sqlite") as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS packing_rate_cache(cache_key TEXT PRIMARY KEY, expires_at INTEGER,value_json TEXT)"
        )
        db.execute("""CREATE TABLE IF NOT EXISTS packing_analysis(partner_id INTEGER,cart_quote_id TEXT,
                      created_at INTEGER,input_json TEXT,result_json TEXT,exchanges_json TEXT)""")
        db.execute(
            "DELETE FROM packing_analysis WHERE created_at < ?", (time.time() - 3600,)
        )
    try:
        options = quote_packed(
            cfg["shipping"],
            address,
            items,
            cfg["partner"],
            {"weight_source": "catalog", "packages": packages},
        )
    except ShippingError:
        raise HTTPException(
            422, "No FedEx rate available. Check the address or request a manual quote."
        ) from None
    units = [i for i in items for _ in range(i["quantity"])]
    snapshot = {
        "items": units,
        "currency": "USD",
        "total": sum(Decimal(i["price"]) for i in units),
    }
    duties = quote_duties(cfg["duties"].get(address.country_code), snapshot, options)
    return [
        dict(
            code=o["service_code"],
            name=o["service_name"],
            freight=int(Decimal(o["amount"]) * 100),
            duties=int(Decimal(d["amount"]) * 100) if d else 0,
            date=o.get("estimated_delivery_date"),
            packing=public_packing(o["packing_result"]),
        )
        for o, d in zip(options, duties)
    ]


@app.post("/payment/{action}")
def payment(action: str, data: dict):
    from payments import (
        PayPal,
        PaymentError,
        payment_payload,
        validate_order,
        verified_capture,
    )
    import uuid

    cfg = settings()["paypal"]
    api = PayPal(cfg)
    order = {
        "id": data["id"],
        "number": "ERP-" + data["id"],
        "currency": "USD",
        "total": format(Decimal(data["due"]) / 100, ".2f"),
        "full_name": data["name"],
        "shipping_json": json.dumps({"address": data["address"]}),
    }
    remote_id = data.get("paypal_id")
    record = {"return_url": data["return_url"], "paypal_order_id": remote_id}

    def key(operation):
        return str(uuid.uuid5(uuid.NAMESPACE_URL, order["number"] + "/" + operation))

    try:
        if action == "start" and not remote_id:
            remote = api.request(
                "POST",
                "/v2/checkout/orders",
                payment_payload(order, record),
                key("create"),
            )
            remote_id = remote.get("id", "")
            record["paypal_order_id"] = remote_id
        else:
            if not remote_id or not re.fullmatch(r"[A-Za-z0-9]{1,40}", remote_id):
                raise HTTPException(409, "Payment not started")
            remote = api.request("GET", "/v2/checkout/orders/" + remote_id)
        validate_order(remote, order, record)
        if action == "capture" and remote.get("status") == "APPROVED":
            remote = api.request(
                "POST",
                "/v2/checkout/orders/" + remote_id + "/capture",
                {},
                key("capture"),
            )
        capture = verified_capture(order, record, remote, api)
        href = next(
            (
                x["href"]
                for x in remote.get("links", [])
                if x.get("rel") in ("approve", "payer-action")
            ),
            None,
        )
        if href:
            url = urlsplit(href)
            if url.scheme != "https" or url.hostname not in (
                "www.paypal.com",
                "www.sandbox.paypal.com",
            ):
                raise HTTPException(502, "Unexpected payment approval address")
        return {
            "id": remote_id,
            "approval_url": href,
            "state": remote.get("status"),
            "capture_id": capture["id"]
            if capture and capture["status"] == "COMPLETED"
            else None,
        }
    except PaymentError:
        raise HTTPException(
            502, "PayPal could not confirm the payment. Please try again."
        ) from None


@app.post("/order-rates")
def order_rates(parcel: dict):
    from order_rates import estimate

    return estimate(parcel, settings())


@app.get("/order-usd-rate")
def order_usd_rate():
    """Same USD per KRW as /order-rates. Never expose the partner configuration."""
    partner = settings().get("partner", {})
    if partner.get("currency") != "USD" or not partner.get("exchange_rate"):
        raise HTTPException(503, "Delivery exchange rate unavailable")
    return {"usd_per_krw": str(partner["exchange_rate"])}


def _track_results(groups, numbers):
    """Keep only status codes and times. Never pass recipient data or signatures."""
    events = {}
    seen = set()
    for group in groups:
        if not isinstance(group, dict) or group.get("trackingNumber") not in numbers:
            continue
        number = group["trackingNumber"]
        rows = group.get("trackResults")
        # A reused number may match more than one shipment. Do not guess which one.
        if number in seen or not isinstance(rows, list) or len(rows) != 1:
            seen.add(number)
            events.pop(number, None)
            continue
        seen.add(number)
        row = rows[0]
        if not isinstance(row, dict):
            continue
        info = row.get("trackingNumberInfo")
        if not isinstance(info, dict) or info.get("trackingNumber") != number:
            continue
        error = row.get("error")
        if error:
            if isinstance(error, dict) and error.get("code") == "TRACKING.TRACKINGNUMBER.NOTFOUND":
                events[number] = None
            continue
        detail = row.get("latestStatusDetail") or {}
        scans = row.get("scanEvents") or []
        if not isinstance(detail, dict) or not isinstance(scans, list):
            continue
        events[number] = {
            "code": detail.get("code"), "derived": detail.get("derivedCode"),
            "scans": [
                [s.get("eventType"), s.get("date")] for s in scans if isinstance(s, dict)
            ],
        }
    return events


@app.post("/fedex-track")
def fedex_track(data: dict):
    """Read-only Basic Integrated Visibility. Credentials stay in this service."""
    import requests
    import shipping

    numbers = data.get("tracking")
    if (not isinstance(numbers, list) or not 1 <= len(numbers) <= 30
            or any(not isinstance(n, str) or not re.fullmatch(r"[0-9]{12}", n) for n in numbers)
            or len(set(numbers)) != len(numbers)):
        raise HTTPException(422, "Invalid tracking batch")
    # Basic Integrated Visibility is a separate FedEx project. Never retry
    # with credentials used to quote or book shipments.
    cfg = settings().get("fedex_tracking")
    if not isinstance(cfg, dict) or not all(
        isinstance(cfg.get(k), str) and cfg[k].strip()
        for k in ("environment", "client_id", "client_secret")
    ):
        raise HTTPException(503, "Production tracking unavailable")
    if shipping._base_url(cfg).rstrip("/") != "https://apis.fedex.com":
        raise HTTPException(503, "Production tracking unavailable")
    try:
        token = shipping._token(cfg)
    except Exception:
        raise HTTPException(503, "Tracking authentication unavailable") from None
    try:
        response = requests.post(
            "https://apis.fedex.com/track/v1/trackingnumbers",
            headers={"Authorization": "Bearer " + token, "X-locale": "en_US"},
            json={
                "trackingInfo": [{"trackingNumberInfo": {"trackingNumber": n}} for n in numbers],
                "includeDetailedScans": True,
            },
            timeout=(4, 18), allow_redirects=False,
        )
        if response.status_code != 200:
            raise HTTPException(502, "Tracking unavailable")
        groups = response.json()["output"]["completeTrackResults"]
        if not isinstance(groups, list):
            raise ValueError
    except (requests.RequestException, ValueError, KeyError, TypeError):
        raise HTTPException(502, "Tracking unavailable") from None
    return _track_results(groups, numbers)


@app.post("/fedex-ship")
def fedex_ship(data: dict):
    """Private, synchronous, one-package Ship API. Never replay a Create call."""
    import requests
    import shipping

    cfg = settings()["shipping"]
    origin = shipping._base_url(cfg)
    if origin.rstrip("/") != "https://apis.fedex.com":
        return {"rejected": "PRODUCTION.NOT.CONFIGURED"}
    shipment = data["shipment"]
    try:
        apply_invoice_images(shipment, cfg)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {"rejected": "ETD.IMAGE.CONFIGURATION"}
    try:
        token = shipping._token(cfg)
    except Exception:
        return {"rejected": "OAUTH.UNAVAILABLE"}
    shipment["pickupType"] = cfg["pickup_type"]
    account = {"value": cfg["account_number"]}
    payload = {
        "requestedShipment": shipment, "accountNumber": account,
        "labelResponseOptions": "LABEL", "shipAction": "CONFIRM",
        "processingOptionType": "SYNCHRONOUS_ONLY",
    }
    try:
        response = requests.post(
            origin.rstrip("/") + "/ship/v1/shipments",
            headers={"Authorization": "Bearer " + token, "X-locale": "en_US",
                     "x-customer-transaction-id": data["reference"]},
            json=payload, timeout=(5, 50), allow_redirects=False,
        )
        if response.status_code == 401:
            with shipping._token_lock:
                shipping._tokens.clear()
        if response.status_code in (400, 401, 403, 422):
            code = "HTTP_" + str(response.status_code)
            try:
                error = response.json()["errors"][0]["code"]
                if re.fullmatch(r"[A-Z0-9._-]{1,90}", error):
                    code = error
            except (ValueError, KeyError, TypeError, IndexError):
                pass
            return {"rejected": code}
        if response.status_code not in (200, 201):
            return {"uncertain": True}
        return response.json()
    except (requests.RequestException, ValueError):
        return {"uncertain": True}
