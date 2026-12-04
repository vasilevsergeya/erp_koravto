"""Supplier evidence used by the assistant. Each query retains its own completion state."""

import asyncio
import configparser
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from app.integrations.parts import normalize_part_number
from app.services.catalog_quotes import (
    LOOKUP_SECONDS,
    amount_usd,
    assistant_parts_client,
    supplier_lookup,
)

CATALOG = Path("/data/nomenclature/catalog.sqlite")


def catalog_membership(number):
    with closing(sqlite3.connect(CATALOG.as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
        row = db.execute(
            "SELECT newest_year FROM articles WHERE part_number=? AND nomenclature_type='MOBS'",
            (number,),
        ).fetchone()
    if row is None:
        return {"found": False, "year": None}
    if row[0] is None or row[0] == "":
        return {"found": True, "year": None}
    year = int(row[0])
    if not 1900 <= year <= 2100:
        raise ValueError("invalid_model_year")
    return {"found": True, "year": year}


def price_field(value):
    if value is None or value == "":
        return None
    price = Decimal(str(value))
    if not price.is_finite() or price < 0 or price > 10**12:
        raise ValueError("invalid_price")
    return format(price, "f") if price > 0 else None


async def checked(read, number):
    details = {}
    result = await supplier_lookup(read, number, details)
    if result is None:
        return {"state": "not_found" if details.get("status") == "not_found" else "error"}
    return {"state": "ok", **result}


async def fetch_part(client, number, formula, membership=catalog_membership):
    fact = {"number": number, "checked_at": datetime.now(timezone.utc).isoformat()}

    async def price():
        data = await client.mobis_price(number)
        if data["part_number"] != number:
            raise ValueError("invalid_number")
        prices = [price_field(data["sale_usd_" + brand]) for brand in ("HYUNDAI", "KIA")]
        values = [p for p in prices if p is not None]
        name = data.get("english_name")
        if name is not None and not isinstance(name, str):
            raise ValueError("invalid_name")
        return {"usd": max(values, key=Decimal) if values else None, "name": (name or "").strip()}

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
        qty = item["stock"]
        if qty is not None and (type(qty) != int or qty < 0):
            raise ValueError("invalid_stock")
        return {
            "usd": amount_usd(formula, item["price"]),
            "available": None if qty is None else qty > 0,
        }

    if "." not in number:
        p, s = await asyncio.gather(checked(price, number), checked(stores, number))
        fact["mobis"] = {"price": p, "stores": s}
        if "error" in (p["state"], s["state"]) or p["state"] != "ok" or s["state"] != "ok":
            return fact
        if not s["available"]:
            try:
                fact["mobs_catalog"] = await asyncio.to_thread(membership, number)
            except (OSError, sqlite3.Error, TypeError, ValueError):
                fact["mobs_catalog"] = {"error": True}
        if p["usd"] or s["available"]:
            return fact
    fact["renault"] = await checked(renault, number)
    return fact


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


def outcome(fact, year_limit, price_limit):
    m = fact.get("mobis")
    if m:
        p, s = m["price"], m["stores"]
        if p["state"] != "ok" or s["state"] != "ok":
            return "human", "catalog_incomplete"
        if s["available"]:
            if not p["usd"]:
                return "human", "missing_price"
            return ("T33" if p["name"] else "generate"), ""
        local = fact.get("mobs_catalog", {})
        if p["usd"]:
            if local.get("error") or "found" not in local:
                return "human", "catalog_unavailable"
            old = local["found"] and local.get("year") is not None and local["year"] <= year_limit
            return ("T34" if old and Decimal(p["usd"]) < Decimal(str(price_limit)) else "T59"), ""
    result = fact.get("renault", {})
    if m and result.get("state") == "not_found" and "found" in fact.get("mobs_catalog", {}):
        return "T60", ""
    if result.get("state") == "ok" and result.get("usd") and result.get("available"):
        return "generate", ""
    return "human", {"not_found": "part_not_found", "ok": "stock_unconfirmed"}.get(
        result.get("state"), "catalog_unavailable"
    )
