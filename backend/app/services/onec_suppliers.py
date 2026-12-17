"""Read the current supplier directory. Contact fields stay in the response only."""

from uuid import UUID

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, ValidationError

from app.integrations.onec import OneCError, customer_endpoint
from app.services.onec_customers import connection_settings


class ProductType(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    code: str
    name: str


class OneCSupplier(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    id: UUID
    code: str
    name: str
    first_name: str
    last_name: str
    address1: str
    phones: list[str]
    notes: str
    # Older versions of the extension omit this field. Do not allow picking
    # until the supplier's types can be verified.
    product_types: list[ProductType] | None = None

    @property
    def label(self) -> str:
        contact = f"{self.first_name} {self.last_name}".strip()
        return self.name or contact or self.code or str(self.id)


class Directory(BaseModel):
    suppliers: list[OneCSupplier]


def fetch_suppliers(db) -> dict[UUID, OneCSupplier]:
    (base, username, password), _ = connection_settings(db)
    db.commit()  # Release the DB connection before waiting for 1C.
    if not all((base, username, password)):
        raise HTTPException(503, "Подключение к 1С не настроено.")
    try:
        url = customer_endpoint(base).rsplit("/", 1)[0] + "/suppliers"
        response = httpx.get(
            url,
            auth=(username, password),
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(30, connect=5),
        )
        if response.status_code in (401, 403):
            raise HTTPException(403, "Проверьте права чтения поставщиков в 1С.")
        if response.status_code == 404:
            raise HTTPException(
                503, "Список поставщиков недоступен. Обновите расширение «Коравто» в 1С."
            )
        response.raise_for_status()
        items = Directory.model_validate(response.json()).suppliers
        result = {item.id: item for item in items}
        if len(result) != len(items) or any(not key.int for key in result):
            raise ValueError
        return result
    except httpx.TimeoutException:
        raise HTTPException(504, "1С не ответила вовремя. Повторите запрос.") from None
    except (OneCError, httpx.HTTPError, ValidationError, ValueError):
        raise HTTPException(502, "Не удалось получить список поставщиков из 1С.") from None
