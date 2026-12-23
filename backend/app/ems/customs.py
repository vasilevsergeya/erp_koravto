"""Issue-only USD declaration shared by Korea Post and FedEx."""

from decimal import ROUND_HALF_UP, Decimal

from fastapi import HTTPException
from pydantic import Field

from app.ems.parcel import MAX_ITEMS, Input, Parcel


class CustomsRow(Input):
    # Index in the signed 1C invoice, independent of the current table order.
    # An explicit null marks a manual addition, which has no 1C identifiers.
    source_index: int | None = Field(strict=True, ge=0, lt=100)
    fitted: bool = Field(default=False, strict=True)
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
            if (index != pos - 1 or item.qty != source.qty or item.cents != source.cents
                    or (ref.fitted and item.cents % item.qty)):
                edited = True
        return edited


def unit_usd(cents: int, qty: int, *, fitted: bool = False) -> Decimal:
    # Fit directly to cents without first rounding at the legacy precision.
    precision = Decimal("0.01" if fitted else "0.000001")
    return (Decimal(cents) / (100 * qty)).quantize(precision, rounding=ROUND_HALF_UP)


def unit_prices(parcel: Parcel, customs: Customs | None) -> list[Decimal]:
    return [
        unit_usd(item.cents, item.qty, fitted=customs is not None and customs.rows[i].fitted)
        for i, item in enumerate(parcel.items)
    ]


def customs_snapshot(parcel: Parcel, edited: bool, customs: Customs | None = None) -> dict:
    prices = unit_prices(parcel, customs)
    data: dict = {
        "customs_cents": parcel.total,
        "customs_edited": edited,
        "unit_usd": [str(price) for price in prices],
    }
    if customs is not None:
        data["source_indices"] = [ref.source_index for ref in customs.rows]
        if any(ref.fitted for ref in customs.rows):
            data["rounding_cents"] = [
                item.cents - int(price * 100) * item.qty if ref.fitted else None
                for item, price, ref in zip(parcel.items, prices, customs.rows, strict=True)
            ]
    return data
