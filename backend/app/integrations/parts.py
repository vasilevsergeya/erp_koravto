"""Async client for ERP's Mobis and Renault services (no credentials in code)."""
import re
from datetime import datetime, timedelta, timezone
from typing import Literal
from urllib.parse import quote

import httpx


def normalize_part_number(value: str) -> str:
    return re.sub(r"[\s\-‐‑‒–—−]+", "", value).upper()


class PartsClient:
    """Use as an async context manager; errors remain errors, never zero stock.

    Internal URLs: http://mobis:8000/api/v1 and http://renault:8000.
    External URLs: https://erp.korean.parts/api/mobis/v1 and
    https://erp.korean.parts/api/renault. Credentials are supplied by the caller.
    """

    def __init__(
        self,
        *,
        mobis_auth: tuple[str, str],
        renault_auth: tuple[str, str],
        mobis_url: str = "http://mobis:8000/api/v1",
        renault_url: str = "http://renault:8000",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.mobis = httpx.AsyncClient(
            base_url=mobis_url.rstrip("/") + "/", auth=mobis_auth,
            timeout=httpx.Timeout(180, connect=10), transport=transport,
        )
        self.renault = httpx.AsyncClient(
            base_url=renault_url.rstrip("/") + "/", auth=renault_auth,
            timeout=httpx.Timeout(300, connect=10), transport=transport,
        )

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        await self.mobis.aclose()
        await self.renault.aclose()

    def assistant_source(self, count: int) -> None:
        # Only the internal service may receive a scheduling hint.
        if self.mobis.base_url.host == "mobis":
            self.mobis.headers["X-Mobis-Source"] = "bulk" if count > 10 else "ai"

    def _mobis_result(self, response: httpx.Response) -> dict:
        response.raise_for_status()
        data = response.json()
        if "X-Mobis-Source" in self.mobis.headers:
            age = response.headers.get("Age", "0")
            if not (age.isascii() and age.isdecimal() and len(age) <= 10):
                raise ValueError("invalid_mobis_age")
            data["_source_at"] = (datetime.now(timezone.utc) - timedelta(seconds=int(age))).isoformat()
        return data

    async def mobis_price(self, part_number: str, brand: Literal["HYUNDAI", "KIA"] | None = None) -> dict:
        return await self._mobis_part(part_number, "price", brand)

    async def mobis_stores(self, part_number: str, brand: Literal["HYUNDAI", "KIA"] | None = None) -> dict:
        return await self._mobis_part(part_number, "stores", brand)

    async def mobis_availability(self, part_number: str) -> dict:
        number = quote(normalize_part_number(part_number), safe="")
        url = self.mobis.base_url.copy_with(path=f"/internal/assistant/parts/{number}/availability")
        response = await self.mobis.get(url)
        return self._mobis_result(response)

    async def _mobis_part(self, part_number: str, kind: str, brand: str | None) -> dict:
        response = await self.mobis.get(
            f"parts/{quote(normalize_part_number(part_number), safe='')}/{kind}",
            params={"brand": brand} if brand else {},
        )
        return self._mobis_result(response)

    async def renault_parts(self, part_numbers: list[str]) -> dict:
        response = await self.renault.post("parts", json={"part_numbers": [normalize_part_number(part) for part in part_numbers]})
        response.raise_for_status()
        return response.json()
