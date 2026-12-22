"""Use the 1C package code only when there are no measured sides."""

from decimal import Decimal

from pydantic import BaseModel


class FedexPackaging(BaseModel, frozen=True):
    code: str
    name: str
    sizes: str


# FedEx South Korea Service Guide, "Find the perfect package for your shipment".
# These are *inside* sizes for reference, not measured outer dimensions.
# https://www.fedex.com/content/dam/fedex/apac-asia-pacific/downloads/fedex-apac-service-guide-en-kr.pdf
CATALOG = {entry.code: entry for entry in (
    FedexPackaging(code="FEDEX_BOX", name="FedEx Box", sizes=(
        "Small 31,12 × 27,69 × 3,81 см · Medium 33,66 × 29,21 × 6,03 см · Large 45,4 × 31,43 × 7,62 см"
    )),
    FedexPackaging(code="FEDEX_PAK", name="FedEx Pak", sizes=(
        "Padded 29,85 × 37,5 см · Pak 30,48 × 39,37 см · Extra Large 44,45 × 52,71 см"
    )),
    FedexPackaging(code="FEDEX_TUBE", name="FedEx Tube", sizes="96,52 × 15,24 × 15,24 см"),
)}


def standard_packaging(
    code: str, length: int | Decimal, width: int | Decimal, height: int | Decimal,
) -> FedexPackaging | None:
    if length or width or height:
        return None
    return CATALOG.get("_".join(code.upper().split()))
