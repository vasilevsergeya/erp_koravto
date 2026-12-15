"""ZeroTier /stock adapter, installed beside the existing private service."""

import asyncio
import json
import os

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse, RedirectResponse

from app import StockRequest, StockResponse, RESPONSES
from parser import normalize_part_number

app = FastAPI(title="KORAVTO · Mobis Stock API", version="1.2.0")
SOCKET = os.getenv("MOBIS_STOCK_SOCKET", "/run/mobis-stock-pool/pool.sock")


async def call_pool(op, **data):
    try:
        async with asyncio.timeout(60):
            reader, writer = await asyncio.open_unix_connection(SOCKET)
            try:
                writer.write(json.dumps(dict(op=op, **data)).encode() + b"\n")
                await writer.drain()
                reply = json.loads(await reader.readline())
            finally:
                writer.close()
                await writer.wait_closed()
    except (ValueError, OSError, TimeoutError) as exc:
        raise HTTPException(503, "Stock service unavailable") from exc
    if reply["status"] != 200:
        raise HTTPException(reply["status"], "Request failed")
    return reply["data"]


@app.get("/", include_in_schema=False)
async def home():
    return RedirectResponse("/docs")


@app.get("/health")
async def health():
    await call_pool("status")
    return {
        "status": "ok",
        "service": "mobis-stock",
        "version": "1.2.0",
        "proxy_mode": "required",
    }


@app.get("/api/mobis/proxies")
async def status():
    return JSONResponse(
        await call_pool("status"), headers={"Cache-Control": "no-store"}
    )


async def check(number):
    try:
        part_number = normalize_part_number(number)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    result = await call_pool("stock", part_number=part_number)
    return JSONResponse(
        result,
        status_code=200 if result["status"] == "ok" else 503,
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/mobis/stock", response_model=StockResponse, responses=RESPONSES)
async def get_stock(part_number: str = Query(min_length=1, max_length=64)):
    return await check(part_number)


@app.post("/api/mobis/stock", response_model=StockResponse, responses=RESPONSES)
async def post_stock(request: StockRequest):
    return await check(request.part_number)
