"""Fresh storefront prices for verified manufacturer SKUs. Never follow a result URL."""

import asyncio
import logging
import re
from decimal import Decimal
from urllib.parse import quote

import httpx

ORIGIN = "https://crdi.online"
TIMEOUT = 3


def search_url(number):
    return ORIGIN + "/search?q=" + quote(number, safe="")


async def exact_variant(client, number, suffix):
    response = await client.get(
        "/search/suggest.json",
        params={
            "q": number,
            "resources[type]": "product",
            "resources[limit]": 10,
        },
    )
    response.raise_for_status()
    products = response.json()["resources"]["results"]["products"]
    if not isinstance(products, list):
        raise ValueError()
    failed = False
    for item in products[:10]:
        handle = item["handle"]
        if not isinstance(handle, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,255}", handle):
            continue
        path = "/products/" + handle
        try:
            response = await client.get(path + ".js")
            if response.status_code == 404:
                continue
            response.raise_for_status()
            for variant in response.json()["variants"]:
                if variant.get("sku") != number + suffix:
                    continue
                cents = variant["price"]
                if type(cents) is not int or cents <= 0 or cents > 10**12:
                    raise ValueError()
                return {"site_usd": f"{Decimal(cents) / 100:.2f}", "site_url": ORIGIN + path}
        except (httpx.HTTPError, AttributeError, KeyError, TypeError, ValueError):
            failed = True
    if failed:
        raise ValueError()
    return None


async def check(client, number, suffix):
    fallback = {"site_url": search_url(number), "site_usd": None}
    for _ in range(2):
        try:
            async with asyncio.timeout(TIMEOUT):
                found = await exact_variant(client, number, suffix)
                return found or {**fallback, "site_status": "not_found"}
        except (TimeoutError, httpx.HTTPError, AttributeError, KeyError, TypeError, ValueError):
            continue
    return {**fallback, "site_status": "error"}


async def enrich(quotes, *, transport=None):
    limit = asyncio.Semaphore(4)

    async def one(q):
        supplier = q.get("renault") or q.get("mobis", {}).get("price", {})
        if supplier.get("state") != "ok" or not supplier.get("usd"):
            return
        async with limit:
            q.update(await check(client, q["number"], "_RNKR" if q.get("renault") else "_MOBS"))
        q["catalog_usd"] = supplier["usd"]
        if q["site_usd"] and abs(Decimal(q["site_usd"]) - Decimal(q["catalog_usd"])) > Decimal(
            "0.01"
        ):
            logging.getLogger("crm").warning(
                "catalog.price_mismatch",
                extra={
                    "part_number": q["number"],
                    "catalog_usd": q["catalog_usd"],
                    "site_usd": q["site_usd"],
                },
            )

    async with httpx.AsyncClient(
        base_url=ORIGIN,
        timeout=TIMEOUT,
        follow_redirects=False,
        transport=transport,
        trust_env=False,
    ) as client:
        await asyncio.gather(*(one(q) for q in quotes))


def select_prices(quotes, *, use_higher_site_price=False):
    """Apply the policy once, before both stock thresholds and draft rendering."""
    for q in quotes:
        supplier = q.get("renault") or q.get("mobis", {}).get("price", {})
        if supplier.get("state") != "ok" or not supplier.get("usd"):
            continue
        price = Decimal(supplier["usd"])
        if use_higher_site_price and q.get("site_usd"):
            price = max(price, Decimal(q["site_usd"]))
        q["chosen_usd"] = f"{price:.2f}"


def notices(quotes, *, use_higher_site_price=False):
    missing = [q["number"] for q in quotes if q.get("site_status") == "not_found"]
    if missing:
        yield "Товара нет на сайте: " + ", ".join(missing)
    for q in quotes:
        if "catalog_usd" not in q:
            continue
        if q.get("site_status") == "not_found":
            continue
        elif not q.get("site_usd"):
            msg = "Цена на сайте не проверена"
        elif abs(Decimal(q["site_usd"]) - Decimal(q["catalog_usd"])) > Decimal("0.01"):
            policy = "большая" if use_higher_site_price else "цена каталога"
            msg = f"Цена: каталог {q['catalog_usd']}, сайт {q['site_usd']}. В ответе {policy}"
        else:
            continue
        yield (q["number"] + " · " if len(quotes) > 1 else "") + msg


async def quick_link(raw, *, transport=None):
    """For manual T33/T77 there is no quote. Do not guess the supplier of ambiguous SKUs."""
    import sqlite3

    from app.integrations.parts import normalize_part_number
    from app.services.parts_pricing import catalog_articles

    number = normalize_part_number(raw)
    if not re.fullmatch(r"[A-Z0-9.]{3,40}", number):
        return search_url(raw.strip())
    try:
        products = await asyncio.to_thread(catalog_articles, number)
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return search_url(number)
    if len(products) != 1:
        return search_url(number)
    suffix = "_RNKR" if "RENAULT" in products else "_MOBS"
    async with httpx.AsyncClient(
        base_url=ORIGIN,
        timeout=TIMEOUT,
        follow_redirects=False,
        transport=transport,
        trust_env=False,
    ) as client:
        return (await check(client, number, suffix))["site_url"]
