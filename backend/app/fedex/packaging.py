"""FedEx packaging selected in 1C takes precedence over measured sides."""

from pydantic import BaseModel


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


def standard_packaging(code: str) -> FedexPackaging | None:
    key = "_".join(code.upper().split()).replace("_KG_BOX", "KG_BOX")
    if key in ("", "YOUR_PACKAGING"):
        return None
    return CATALOG.get(key, UNSUPPORTED)
