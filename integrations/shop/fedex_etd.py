"""Use previously uploaded FedEx images only for the configured exporter's ETD invoice."""

import json
import re
from pathlib import Path


_PROFILE = Path("/provider/fedex-etd.json")

# FedEx Commercial Invoice Country List, 2026-12-28. KR export allows both.
# https://www.fedex.com/content/dam/fedex/us-united-states/services/Commercial_Invoice_Country_List.pdf
# Import: FedEx Document Supported = YES, both images OPTIONAL or REQUIRED.
# This includes EWO. Unknown destinations never receive the exporter's signature.
_BOTH = frozenset("""
    AD AE AF AG AI AM AO AR AS AT AU AX AZ BA BD BE BF BG BH BI BN BO BR BT BW
    BY BZ CA CD CG CH CI CK CL CM CN CR CY CZ DE DJ DK DM DO EE EG ER ES ET FI
    FM FO FR GA GB GE GF GH GL GM GN GT GU GY GZ HK HN HR HT HU ID IE IL IN IQ
    IS IT JM JO JP KE KG KH KN KR KV KW KZ LA LB LI LK LR LS LT LU LV MA MC MD
    MG MH MK ML MN MO MP MQ MR MS MT MU MV MW MX MY MZ NA NE NG NI NL NO NZ OM
    PA PE PF PG PH PK PL PR PS PT PW PY QA RO RS RW SA SC SE SG SI SK SM SN SR
    TC TD TG TH TN TO TR TT TW TZ UG US UY UZ VA VC VG VI VN VU WF WS ZM
""".split())


def _usages(cfg, shipper, destination):
    if destination not in _BOTH and destination != "BJ":
        return []
    try:
        profile = json.loads(_PROFILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []  # Unconfigured deployments retain the original FedEx behavior.

    # Image indexes are scoped to a FedEx account/project. Never reuse a signature
    # for a different account or legal entity after a provider or exporter change.
    for key in ("account_number", "client_id"):
        if not cfg.get(key) or cfg[key] != profile[key]:
            raise ValueError("FedEx account mismatch")
    if not profile["company"] or shipper["contact"]["companyName"] != profile["company"]:
        raise ValueError("Exporter mismatch")
    if not profile["registration"] or not any(
        t["tinType"] == "BUSINESS_NATIONAL" and t["number"] == profile["registration"]
        for t in shipper["tins"]
    ):
        raise ValueError("Exporter registration mismatch")

    signature, letterhead = profile["signature"], profile["letterhead"]
    if signature == letterhead or not all(
        re.fullmatch(r"IMAGE_[1-5]", value) for value in (signature, letterhead)
    ):
        raise ValueError("Invalid FedEx image indexes")
    usages = [{"id": signature, "type": "SIGNATURE"}]
    if destination != "BJ":  # Benin prohibits letterhead on import.
        usages.append({"id": letterhead, "type": "LETTER_HEAD"})
    return usages


def apply_invoice_images(shipment, cfg):
    """Enrich a single commercial invoice before the one and only Ship API call."""
    spec = shipment.get("shippingDocumentSpecification") or {}
    invoice = spec.get("commercialInvoiceDetail")
    if invoice is None:
        return
    if "customerImageUsages" in invoice:
        raise ValueError("Image selection is private to the provider")
    services = shipment.get("shipmentSpecialServices") or {}
    if (
        "ELECTRONIC_TRADE_DOCUMENTS" not in services.get("specialServiceTypes", [])
        or "COMMERCIAL_INVOICE" not in spec.get("shippingDocumentTypes", [])
        or "COMMERCIAL_INVOICE" not in services.get("etdDetail", {}).get("requestedDocumentTypes", [])
    ):
        return
    shipper = shipment["shipper"]
    if shipper["address"]["countryCode"] != "KR":
        return
    recipient, = shipment["recipients"]
    usages = _usages(cfg, shipper, recipient["address"]["countryCode"])
    if usages:
        invoice["customerImageUsages"] = usages
