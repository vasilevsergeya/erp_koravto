"""One 1C packaging catalogue for quotes, labels and tracking updates."""

from fastapi import HTTPException
from pydantic import BaseModel

from app.ems.parcel import Parcel


class FedexPackaging(BaseModel, frozen=True):
    code: str
    name: str
    sizes: str = ""


# FedEx South Korea Service Guide, "Find the perfect package for your shipment".
# These are *inside* sizes for reference, not measured outer dimensions.
# https://www.fedex.com/content/dam/fedex/apac-asia-pacific/downloads/fedex-apac-service-guide-en-kr.pdf
SMALL = "31,12 × 27,69 × 3,81 см"
MEDIUM = "33,66 × 29,21 × 6,03 см"
LARGE = "45,4 × 31,43 × 7,62 см"

# All branded values of the 1C PackageTypesFedex enumeration.
CATALOG = {entry.code: entry for entry in (
    FedexPackaging(code="FEDEX_ENVELOPE", name="FedEx Envelope"),
    FedexPackaging(code="FEDEX_BOX", name="FedEx Box",
                   sizes=f"Small {SMALL} · Medium {MEDIUM} · Large {LARGE}"),
    FedexPackaging(code="FEDEX_SMALL_BOX", name="FedEx Small Box", sizes=SMALL),
    FedexPackaging(code="FEDEX_MEDIUM_BOX", name="FedEx Medium Box", sizes=MEDIUM),
    FedexPackaging(code="FEDEX_LARGE_BOX", name="FedEx Large Box", sizes=LARGE),
    FedexPackaging(code="FEDEX_EXTRA_LARGE_BOX", name="FedEx Extra Large Box"),
    FedexPackaging(code="FEDEX_10KG_BOX", name="FedEx 10 kg Box"),
    FedexPackaging(code="FEDEX_25KG_BOX", name="FedEx 25 kg Box"),
    FedexPackaging(code="FEDEX_PAK", name="FedEx Pak", sizes=(
        "Padded 29,85 × 37,5 см · Pak 30,48 × 39,37 см · Extra Large 44,45 × 52,71 см"
    )),
    FedexPackaging(code="FEDEX_TUBE", name="FedEx Tube", sizes="96,52 × 15,24 × 15,24 см"),
)}
UNSUPPORTED = FedexPackaging(code="UNSUPPORTED", name="Неизвестный тип упаковки")
OWN = FedexPackaging(code="YOUR_PACKAGING", name="Своя упаковка")
PACKAGING_TYPES = [OWN, *CATALOG.values()]


def standard_packaging(code: str) -> FedexPackaging | None:
    key = "_".join(code.upper().split()).replace("_KG_BOX", "KG_BOX")
    if key in ("", "YOUR_PACKAGING"):
        return None
    return CATALOG.get(key, UNSUPPORTED)


def packaging_code(raw: str) -> str:
    return (standard_packaging(raw) or OWN).code


def selected_packaging(code: str) -> FedexPackaging | None:
    """Only accept known codes, never a custom name or dimensions from a preset."""
    if code == OWN.code:
        return None
    if code not in CATALOG:
        raise HTTPException(422, "Выберите тип упаковки из списка.")
    return CATALOG[code]


def tracking_package(
    p: Parcel, original: Parcel, code: str | None, source: dict, *, fedex: bool = False,
) -> dict:
    """Freeze measured values for 1C before booking. Never rebuild them from a later invoice."""
    if code is None:
        # A legacy form did not ask the operator to confirm a package write.
        if p.gross != original.gross:
            raise HTTPException(409, "Обновите форму и подтвердите тип упаковки и вес.")
        return {}
    branded = selected_packaging(code)
    sides = (p.length, p.width, p.height)
    if not all(sides) and (not fedex or not branded or any(sides)):
        raise HTTPException(422, "Укажите все три размера посылки в сантиметрах.")
    if not p.gross:
        raise HTTPException(422, "Укажите полный вес посылки в граммах.")
    package: dict = {"weight_kg": p.gross / 1000, "fedex_package_type": code}
    if all(sides):
        package.update(length=p.length, width=p.width, height=p.height)
    # Older 1C services accept the track alone. This is safe only when the
    # operator did not change anything that needs to be written back.
    if (not source.get("tracking_package_write") and p.gross == original.gross
            and code == source["packaging_type"]
            and (not any(sides) or sides == (original.length, original.width, original.height))):
        return {}
    return {"onec_package": package}
