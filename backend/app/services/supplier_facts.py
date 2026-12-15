"""Supplier evidence used by the assistant. Each query retains its own completion state."""

import asyncio
import configparser
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from enum import IntEnum

from app.integrations.parts import normalize_part_number
from app.services.catalog_quotes import (
    LOOKUP_SECONDS,
    assistant_parts_client,
    supplier_lookup,
)
from app.services.parts_pricing import amount_usd, catalog_articles
from app.services.site_prices import search_url


async def checked(read, number):
    details = {}
    result = await supplier_lookup(read, number, details)
    if result is None:
        return {"state": "not_found" if details.get("status") == "not_found" else "error"}
    return {"state": "ok", **result}


async def fetch_part(client, number, formula, membership=catalog_articles):
    fact = {"number": number, "checked_at": datetime.now(timezone.utc).isoformat()}

    try:
        articles = await asyncio.to_thread(membership, number)
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return {**fact, "catalog_error": True}
    fact["catalog_member"] = bool(articles)
    mobis = articles.get("MOBS")
    mobis_markup = mobis["markup"] if mobis else 0
    renault_markup = articles.get("RENAULT", {}).get("markup", 0)

    async def price():
        data = await client.mobis_price(number)
        if data["part_number"] != number:
            raise ValueError("invalid_number")
        prices = [
            amount_usd(formula, data["price_" + brand], mobis_markup)
            for brand in ("HYUNDAI", "KIA")
        ]
        values = [p for p in prices if p is not None and Decimal(p) > 0]
        name = data.get("english_name")
        if name is not None and not isinstance(name, str):
            raise ValueError("invalid_name")
        return {
            "usd": max(values, key=Decimal) if values else None,
            "name": (name or "").strip(),
            "extra_markup_krw": mobis_markup,
        }

    async def stores():
        data = await client.mobis_stores(number)
        if data["part_number"] != number or len(data["brands"]) != 2:
            raise ValueError("invalid_stores")
        brands = {b["brand"]: b["stores"] for b in data["brands"]}
        if brands.keys() != {"HYUNDAI", "KIA"} or not all(
            isinstance(s, list) for s in brands.values()
        ):
            raise ValueError("invalid_stores")
        return {"available": any(brands.values())}

    async def renault():
        data = await client.renault_parts([number])
        (item,) = data["items"]
        if item["part_number"] != number:
            raise ValueError("invalid_number")
        qty = item.get("stock")
        if qty is not None and (type(qty) is not int or qty < 0):
            raise ValueError("invalid_stock")
        return {
            "usd": amount_usd(formula, item["price"], renault_markup),
            "extra_markup_krw": renault_markup,
            "available": None if qty is None else qty > 0,
        }

    if "." not in number:
        p, s = await asyncio.gather(checked(price, number), checked(stores, number))
        fact["mobis"] = {"price": p, "stores": s}
        if p["state"] != "ok" or s["state"] != "ok":
            return fact
        if not s["available"]:
            fact["mobs_catalog"] = {
                "found": mobis is not None,
                "year": mobis["year"] if mobis else None,
            }
        if p["usd"] or s["available"]:
            return fact
    fact["renault"] = await checked(renault, number)
    return fact


def recognized_number(quote):
    mobis = quote.get("mobis", {})
    return bool(quote.get("catalog_member") or quote.get("mobs_catalog", {}).get("found")
                or mobis.get("price", {}).get("usd") or mobis.get("stores", {}).get("available")
                or quote.get("renault", {}).get("state") == "ok")


async def fetch_parts(numbers, formula):
    limit = asyncio.Semaphore(3)

    async def one(client, n):
        async with limit:
            return await fetch_part(client, normalize_part_number(n), formula)

    try:
        async with assistant_parts_client() as client, asyncio.timeout(LOOKUP_SECONDS):
            return await asyncio.gather(*(one(client, n) for n in numbers))
    except (OSError, TimeoutError, configparser.Error):
        return []


class CatalogKind(IntEnum):
    AVAILABLE = 1
    UNAVAILABLE = 2
    LIKELY_UNAVAILABLE = 3
    CHECK_STOCK = 4
    NOT_FOUND = 5
    CHECK_PRICE = 6


SINGLE_TEMPLATE = dict(zip(CatalogKind, ("T33", "T34", "T60", "T59", "T62", "T63"), strict=True))
CHECK_SUPPLIERS = {CatalogKind.LIKELY_UNAVAILABLE, CatalogKind.CHECK_STOCK, CatalogKind.NOT_FOUND, CatalogKind.CHECK_PRICE}


@dataclass(frozen=True)
class CatalogAnswer:
    number: str
    kind: CatalogKind
    price: str = ""
    description: str = ""
    renault: bool = False
    site_url: str = ""

    def slots(self):
        return {"part_no": self.number, "amount": self.price, "description": self.description,
                "product_link": self.site_url or search_url(self.number)}


def outcome(fact, year_limit, price_limit):
    number = fact["number"]
    error = CatalogAnswer(number, CatalogKind.CHECK_PRICE)
    if fact.get("catalog_error"):
        return error
    year = None
    renault = "." in number
    if not renault:
        m = fact.get("mobis", {})
        p, stores = m.get("price", {}), m.get("stores", {})
        if p.get("state") != "ok" or stores.get("state") != "ok":
            return error
        price, name, available = p.get("usd"), p.get("name", ""), stores.get("available")
        if type(available) is not bool:
            return error
        if available and not price:
            return error
        if not available:
            local = fact.get("mobs_catalog", {})
            if "found" not in local or local.get("error"):
                return error
            year = local.get("year") if local["found"] else None
        renault = not price
    if renault:
        r = fact.get("renault", {})
        if r.get("state") == "not_found":
            return CatalogAnswer(number, CatalogKind.NOT_FOUND)
        if r.get("state") != "ok" or not r.get("usd"):
            return error
        price, name, available, year = r["usd"], "", r.get("available"), None
    price = fact.get("chosen_usd") or price
    if Decimal(price) <= 0:
        return error
    if available:
        kind = CatalogKind.AVAILABLE
    elif Decimal(price) >= Decimal(str(price_limit)):
        kind = CatalogKind.LIKELY_UNAVAILABLE
    elif year is not None and year <= year_limit:
        kind = CatalogKind.UNAVAILABLE
    else:
        kind = CatalogKind.CHECK_STOCK
    return CatalogAnswer(number, kind, price, name, renault, fact.get("site_url", ""))
