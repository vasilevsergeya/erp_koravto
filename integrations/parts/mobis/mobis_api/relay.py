"""Compatibility entrypoint for the standalone API. A single TLS call per lookup."""

from contextlib import asynccontextmanager
import os
from pathlib import Path
import re
import secrets
from typing import Literal

from fastapi import FastAPI, Depends, HTTPException, Query, Request
from fastapi.security import HTTPBasic, HTTPBasicCredentials
import httpx
from pydantic import BaseModel

from .config import load_settings
from .models import StoresResponse

settings = load_settings()
auth = HTTPBasic()


@asynccontextmanager
async def lifespan(app):
    base = os.environ["MOBIS_RELAY_URL"].rstrip("/")
    if not base.startswith("https://"):
        raise ValueError("ERP relay requires TLS")
    token = Path(os.environ["MOBIS_RELAY_TOKEN_FILE"]).read_text().strip()
    if not re.fullmatch("[0-9a-f]{64}", token):
        raise ValueError("Invalid relay token")
    async with httpx.AsyncClient(
        base_url=base + "/",
        auth=("mobis-relay", token),
        trust_env=False,
        timeout=httpx.Timeout(180, connect=6),
        follow_redirects=False,
    ) as client:
        app.state.upstream = client
        yield


app = FastAPI(title="Mobis Python API", version="0.3.0", lifespan=lifespan)


def authenticate(c: HTTPBasicCredentials = Depends(auth)):
    if not (
        secrets.compare_digest(c.username, settings.auth_username)
        and secrets.compare_digest(c.password, settings.auth_password)
    ):
        raise HTTPException(
            401,
            "Invalid authentication credentials",
            headers={"WWW-Authenticate": "Basic"},
        )


class Price(BaseModel):
    part_number: str
    korean_name: str | None
    english_name: str | None
    price_HYUNDAI: str | None
    price_KIA: str | None


@app.get("/health")
async def health():
    return {"status": "ok"}


async def request_part(request, part_number, method, brand):
    number = re.sub(r"[\s\-‐‑‒–—−]+", "", part_number).upper()
    if not re.fullmatch("[A-Z0-9]+", number):
        raise HTTPException(422, "Invalid part number")
    try:
        response = await request.app.state.upstream.get(
            f"parts/{number}/{method}", params={"brand": brand} if brand else {}
        )
        response.raise_for_status()
        return (Price if method == "price" else StoresResponse).model_validate(
            response.json()
        )
    except (httpx.HTTPError, ValueError):
        raise HTTPException(
            503, "MOBIS unavailable", headers={"Retry-After": "5"}
        ) from None


@app.get(
    "/api/v1/parts/{part_number}/price",
    response_model=Price,
    dependencies=[Depends(authenticate)],
)
async def price(
    request: Request,
    part_number: str,
    brand: Literal["KIA", "HYUNDAI"] | None = Query(default=None),
):
    return await request_part(request, part_number, "price", brand)


@app.get(
    "/api/v1/parts/{part_number}/stores",
    response_model=StoresResponse,
    dependencies=[Depends(authenticate)],
)
async def stores(
    request: Request,
    part_number: str,
    brand: Literal["KIA", "HYUNDAI"] | None = Query(default=None),
):
    return await request_part(request, part_number, "stores", brand)
