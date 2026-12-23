"""Issue-only USD declaration shared by Korea Post and FedEx."""

from decimal import ROUND_HALF_UP, Decimal

from fastapi import HTTPException
from pydantic import Field

from app.ems.parcel import MAX_ITEMS, Input, Parcel


class CustomsRow(Input):
    # Index in the signed 1C invoice, independent of the current table order.
    # An explicit null marks a manual addition, which has no 1C identifiers.
    source_index: int | None = Field(strict=True, ge=0, lt=100)
    kind: str = Field(default="", max_length=30, pattern=r"^(?:[A-Z0-9][A-Z0-9_-]*)?$")


class Customs(Input):
    total_cents: int = Field(strict=True, ge=10, le=MAX_ITEMS * 999999999)
    rows: list[CustomsRow] = Field(min_length=1, max_length=MAX_ITEMS)

    def check(self, parcel: Parcel, original: Parcel) -> bool:
        """Validate references and prices, return whether the declared goods changed."""
        if len(self.rows) != len(parcel.items):
            raise HTTPException(422, "Проверьте количество строк в декларации.")
        if self.total_cents != parcel.total:
            raise HTTPException(422, "Customs value не совпадает с суммой товаров.")
        seen: set[int] = set()
        edited = len(parcel.items) != len(original.items)
        for pos, (ref, item) in enumerate(zip(self.rows, parcel.items, strict=True), 1):
            if item.cents < 10 * item.qty:
                raise HTTPException(422, f"Строка {pos}. Минимальная цена за штуку — 0,10 USD.")
            index = ref.source_index
            if index is None:
                edited = True
                continue
            if index >= len(original.items) or index in seen or ref.kind:
                raise HTTPException(422, f"Строка {pos}. Проверьте привязку к накладной 1С.")
            seen.add(index)
            source = original.items[index]
            if item.part != source.part:
                raise HTTPException(409, f"Строка {pos}. Артикул расходится с 1С.")
            if source.origin and item.origin != source.origin:
                raise HTTPException(409, f"Строка {pos}. Страна производства расходится с 1С.")
            if index != pos - 1 or item.qty != source.qty or item.cents != source.cents:
                edited = True
        return edited


def unit_usd(cents: int, qty: int) -> Decimal:
    # A cent remainder need not divide evenly by quantity. The exact line
    # value stays in integer cents even for a recurring unit price.
    return (Decimal(cents) / (100 * qty)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


def customs_snapshot(parcel: Parcel, edited: bool, customs: Customs | None = None) -> dict:
    data: dict = {
        "customs_cents": parcel.total,
        "customs_edited": edited,
        "unit_usd": [str(unit_usd(item.cents, item.qty)) for item in parcel.items],
    }
    if customs is not None:
        data["source_indices"] = [ref.source_index for ref in customs.rows]
    return data
