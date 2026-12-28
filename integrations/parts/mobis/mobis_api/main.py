from __future__ import annotations

import hashlib
import math
import time
import os
from pathlib import Path as FilePath
import re
import secrets
from contextlib import asynccontextmanager
from typing import Literal

import httpx
from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request, Response, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from . import events
from .client import MobisClient, MobisClientError, MobisUnavailableError
from .cache import evidence_age
from .dispatcher import source
from .config import load_settings
from .control import control
from .models import AvailabilityResponse, BrandStores, PriceResponse, Store, StoresResponse
from .parser import MobisBlockedError


settings = load_settings()
security = HTTPBasic()


@asynccontextmanager
async def lifespan(app: FastAPI):
    client = MobisClient(settings)
    app.state.mobis_client = client
    app.state.pricing_url = os.getenv("ERP_MOBIS_PRICING_URL")
    async with httpx.AsyncClient(timeout=3, trust_env=False) as pricing_client:
        app.state.pricing_client = pricing_client
        try:
            async with control(client, os.getenv("MOBIS_POOL_DIR")):
                yield
        finally:
            await client.aclose()


app = FastAPI(title="Mobis Python API", version="0.2.0", lifespan=lifespan)


def verify_basic_auth(request: Request, credentials: HTTPBasicCredentials = Depends(security)) -> None:
    root = os.getenv("MOBIS_POOL_DIR")
    if credentials.username == "mobis-relay" and root:
        digest_file = FilePath(root) / "relay.sha256"
        digest = hashlib.sha256(credentials.password.encode()).hexdigest()
        if digest_file.is_file() and secrets.compare_digest(digest, digest_file.read_text().strip()):
            request.state.relay = True
            return
    username_ok = secrets.compare_digest(credentials.username, settings.auth_username)
    password_ok = secrets.compare_digest(credentials.password, settings.auth_password)
    if not (username_ok and password_ok):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials",
            headers={"WWW-Authenticate": "Basic"},
        )


async def get_client(request: Request):
    kind = request.headers.get("X-Mobis-Source") if request.url.hostname == "mobis" else None
    if kind not in ("ai", "bulk"):
        kind = "ai" if request.url.path.startswith("/internal/assistant/") else "onec"
    token = source.set(kind)
    age_token = evidence_age.set([])
    try:
        # Do not infer identity from an untrusted header on the public endpoint.
        origin = "relay" if getattr(request.state, "relay", False) else (
            kind if kind in ("ai", "bulk") else "service" if request.url.hostname == "mobis" else "public"
        )
        with events.lookup(origin, request.url.path.rstrip("/").rsplit("/", 1)[-1]):
            yield request.app.state.mobis_client
    finally:
        evidence_age.reset(age_token)
        source.reset(token)


def unavailable(client: MobisClient, exc: MobisUnavailableError) -> HTTPException:
    headers = {"Retry-After": client.dispatcher.retry_after()} if exc.retryable else None
    return HTTPException(status_code=503, detail=str(exc), headers=headers)


def set_age(response: Response):
    timestamps = evidence_age.get()
    if timestamps:
        response.headers["Age"] = str(max(0, math.ceil(time.monotonic() - min(timestamps))))
        response.headers["Cache-Control"] = "private, no-store"


def normalize_part_number(part_number: str = Path(..., min_length=1)) -> str:
    number = re.sub(r"[\s\-‐‑‒–—−]+", "", part_number).upper()
    if not re.fullmatch(r"[A-Z0-9]+", number):
        raise HTTPException(422, "Invalid part number")
    return number


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get(
    "/api/v1/parts/{part_number}/price",
    response_model=PriceResponse,
    response_model_by_alias=True,
    dependencies=[Depends(verify_basic_auth)],
)
async def part_price(
    request: Request,
    response: Response,
    part_number: str = Depends(normalize_part_number),
    client: MobisClient = Depends(get_client),
    brand: Literal["HYUNDAI", "KIA"] | None = Query(default=None),
) -> PriceResponse:
    try:
        prices = await client.get_prices(part_number, brand)
    except MobisUnavailableError as exc:
        raise unavailable(client, exc) from exc
    except MobisBlockedError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except MobisClientError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    first = next((price for price in prices.values() if price), None)
    hyundai = prices["HYUNDAI"].price if prices.get("HYUNDAI") else None
    kia = prices["KIA"].price if prices.get("KIA") else None
    sale_prices = {}
    params = {k: v for k, v in (("hyundai", hyundai), ("kia", kia)) if v is not None}
    if params and request.app.state.pricing_url and not getattr(request.state,"relay",False):
        try:
            pricing_response = await request.app.state.pricing_client.get(
                request.app.state.pricing_url, params={**params, "part_number": part_number}
            )
            pricing_response.raise_for_status()
            payload = pricing_response.json()
            sale_prices = {key: payload[key] for key in ("sale_usd_HYUNDAI", "sale_usd_KIA")}
        except (httpx.HTTPError, KeyError, ValueError, TypeError):
            raise HTTPException(503, "Sale pricing unavailable", headers={"Retry-After": "5"}) from None
    set_age(response)
    return PriceResponse(
        part_number=part_number,
        korean_name=first.korean_name if first else None,
        english_name=first.english_name if first else None,
        price_HYUNDAI=hyundai,
        price_KIA=kia,
        **sale_prices,
    )


@app.get(
    "/api/v1/parts/{part_number}/stores",
    response_model=StoresResponse,
    dependencies=[Depends(verify_basic_auth)],
)
async def part_stores(
    response: Response,
    part_number: str = Depends(normalize_part_number),
    client: MobisClient = Depends(get_client),
    brand: Literal["HYUNDAI", "KIA"] | None = Query(default=None),
) -> StoresResponse:
    try:
        stores_by_brand = await client.get_stores(part_number, brand)
    except MobisUnavailableError as exc:
        raise unavailable(client, exc) from exc
    except MobisBlockedError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except MobisClientError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    set_age(response)
    return StoresResponse(
        part_number=part_number,
        brands=[
            BrandStores(
                brand=brand,
                stores=[
                    Store(
                        store_type=store.store_type,
                        name=store.name,
                        address=store.address,
                        phone=store.phone,
                    )
                    for store in stores_by_brand[brand]
                ],
            )
            for brand in stores_by_brand
        ],
    )


@app.get(
    "/internal/assistant/parts/{part_number}/availability",
    include_in_schema=False,
    dependencies=[Depends(verify_basic_auth)],
)
async def assistant_availability(
    request: Request,
    response: Response,
    part_number: str = Depends(normalize_part_number),
    client: MobisClient = Depends(get_client),
) -> AvailabilityResponse:
    # The public reverse proxy preserves the external Host on prefixed routes.
    if request.url.hostname != "mobis":
        raise HTTPException(status_code=404, detail="Not Found")
    try:
        available = await client.has_stock(part_number)
    except MobisUnavailableError as exc:
        raise unavailable(client, exc) from exc
    except (MobisBlockedError, MobisClientError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    set_age(response)
    return AvailabilityResponse(part_number=part_number, available=available)
