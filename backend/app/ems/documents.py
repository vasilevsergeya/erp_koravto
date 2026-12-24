"""Vector EMS non-document label + CN23 and a complete commercial invoice."""

import re
import unicodedata
from io import BytesIO
from typing import NamedTuple

from iso3166 import countries_by_alpha2
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen.canvas import Canvas

from app.ems.koreapost import POSTPAID, valid_track
from app.ems.label import LABEL_SIZES, LabelFormat, draw_label
from app.ems.parcel import Exporter, Parcel, Sender, usd

BLUE = "#173E7D"
ORANGE = "#BD460B"
INK = "#142237"
RULE = "#97A7BA"
WHITE = "#ffffff"


class LegacyRow(NamedTuple):
    """Only for reprinting a pre-itemization snapshot if the original PDF is unavailable."""

    hs: str
    qty: int
    grams: int
    cents: int
    origin: str
    description: str = "CAR PARTS"


def render(
    p: Parcel,
    sender: Sender,
    reference: str,
    stamp: str,
    receipt: dict,
    *,
    label_only: bool = False,
    invoice_only: bool = False,
    label_format: LabelFormat = "a4",
    hide_postage: bool = False,
    fedex_terms: str = "",
    fedex_packaging: str = "",
    fedex_purpose: str = "",
    fedex_products: list[dict[str, str]] | None = None,
    invoice_date: str = "",
    invoice_number: str = "",
    shipping_cents: int | None = None,
    legacy_hs: str | None = None,
    show_product_ids: bool = True,
    postpaid: bool = True,
    production: bool = False,
) -> bytes:
    if label_only and invoice_only:
        raise ValueError("Select either a standalone EMS label or a standalone invoice")
    if label_format != "a4" and not label_only:
        raise ValueError("Custom paper sizes require a standalone EMS label")
    # Earlier EMS snapshots have a Sender and keep their original, compact layout.
    detailed = isinstance(sender, Exporter)
    if fedex_terms and (
        fedex_terms not in ("DDP", "DAP") or label_only or not production
        or not fedex_purpose or not detailed or not invoice_number or not fedex_products
        or len(fedex_products) != len(p.items)
    ):
        raise ValueError("Invalid invoice parameters")
    if production and not fedex_terms and (
        not postpaid or receipt.get("prcpaymethcd") != POSTPAID
        or not valid_track(p.service, receipt.get("tracking", ""), production=True)
    ):
        raise ValueError("Unconfirmed Korea Post receipt")
    data = BytesIO()
    c = Canvas(data, pagesize=LABEL_SIZES[label_format], pageCompression=1)
    title = "EMS / CN23" if production else "TEST - EMS / CN23"
    if fedex_terms:
        title = "FedEx " + fedex_terms
    elif invoice_only:
        title = "EMS" if production else "TEST - EMS"
    elif label_format == "small_label":
        title = "EMS Small Label" if production else "TEST - EMS Small Label"
    c.setTitle(title + ("" if label_only else " / Commercial invoice"))
    c.setAuthor("KORAVTO ERP")
    left = 27
    top = A4[1] - 30
    w = 540
    track = receipt.get("tracking", "")
    country = countries_by_alpha2.get(p.country)
    destination = country.name.upper() if country else p.country
    service = "EMS Premium" if p.service == "32" else "EMS"
    if fedex_terms:
        service = "FedEx " + fedex_terms
    gross = f"{p.gross} g" if p.gross else "PENDING"
    dimensions = (
        f"{p.length} x {p.width} x {p.height} cm"
        if p.length and p.width and p.height
        else "PENDING"
    )
    package_info = f"Packaging   {fedex_packaging}" if fedex_terms and fedex_packaging else f"Dimensions   {dimensions}"

    def box(x, y, width, height, stroke=RULE, fill=None):
        c.setStrokeColor(HexColor(stroke))
        c.setLineWidth(0.55)
        if fill:
            c.setFillColor(HexColor(fill))
        c.rect(left + x, top - y - height, width, height, fill=int(bool(fill)), stroke=1)

    def line(x, y, x2, y2):
        c.setStrokeColor(HexColor(RULE))
        c.setLineWidth(0.45)
        c.line(left + x, top - y, left + x2, top - y2)

    def label(x, y, value, size=9, bold=False, color=INK, width=0, right=False):
        value = unicodedata.normalize("NFKD", str(value))
        value = "".join(ch for ch in value if not unicodedata.combining(ch))
        value = re.sub(r"[^\x20-\x7e]", "?", str(value)) or "-"
        font = "Helvetica-Bold" if bold else "Helvetica"
        available = width or (w - x if not right else x)
        measured = c.stringWidth(value, font, size)
        c.saveState()
        c.setFillColor(HexColor(color))
        c.setFont(font, size)
        c.translate(left + x, top - y)
        if measured > available:
            c.scale(available / measured, 1)
        (c.drawRightString if right else c.drawString)(0, 0, value)
        c.restoreState()

    def band(x, y, width, title, color=BLUE):
        box(x, y, width, 15, color, color)
        label(x + 5, y + 10.8, title, 8, True, WHITE, width - 10)

    def address(x, y, a, sending):
        if sending and isinstance(a, Exporter):
            band(x, y, 270, "Shipper/Exporter")
            box(x, y + 15, 270, 99)
            label(x + 7, y + 33, f"{a.name}, REG NO: {a.registration}", 10, True, INK, 256)
            street = a.street.split(", ", 2)
            district = ", ".join(street[:2]) + ("," if len(street) > 2 else "")
            locality = a.city
            if not fedex_terms and a.region and a.region.casefold() != a.city.casefold():
                locality += ", " + a.region
            label(x + 7, y + 49, f"{a.postal} {locality} {district}", 9, False, INK, 256)
            if len(street) > 2:
                label(x + 7, y + 62, street[2], 9, False, INK, 256)
            label(x + 7, y + 75, "REPUBLIC OF KOREA", 8.5, True, BLUE)
            contacts = "TEL: " + a.phone
            if not fedex_terms and a.mobile and a.mobile != a.phone:
                contacts += "    MOB: " + a.mobile
            label(x + 7, y + 91, contacts, 9, True, INK, 256)
            if a.email:
                label(x + 7, y + 104, a.email, 8.5, False, INK, 256)
            return
        band(
            x,
            y,
            270,
            "FROM     /     Sender" if sending else "TO     /     Addressee",
            ORANGE if sending else BLUE,
        )
        box(x, y + 15, 270, 99)
        label(x + 5, y + 27, "Tel.   " + a.phone, 8, False, INK, 255)
        label(x + 5, y + 42, a.name, 11, True, INK, 258)
        street = a.street
        for n in range(3):
            part = street.partition("\n")[0][:70] if fedex_terms else street[:70]
            if "\n" not in street and len(street) > 70 and " " in part and len(street) < 160 and n == 0:
                part = part.rsplit(" ", 1)[0]
            if part:
                label(x + 5, y + 54 + 10 * n, part, 8.5, False, INK, 258)
            street = street[len(part) :].strip()
        label(x + 5, y + 86, a.city.upper() + "   " + a.region.upper(), 9, True, INK, 257)
        label(
            x + 5,
            y + 98,
            a.postal
            + "   "
            + ("REP. OF KOREA" if sending else destination + "  (" + p.country + ")"),
            9,
            True,
            BLUE,
            257,
        )
        label(x + 5, y + 109, a.email, 7.5, False, INK, 258)

    def test(y):
        box(0, y, w, 21, ORANGE, "#FFF2E5")
        label(7, y + 14, "TEST   /   NOT VALID FOR POSTING", 10, True, ORANGE)
        label(
            w - 7,
            y + 14,
            "KOREA POST DEV" if track else "PREVIEW   /   NO POSTAL REGISTRATION",
            8,
            True,
            ORANGE,
            240,
            True,
        )

    def legacy_table(y, item):
        rows, step = 1, 29
        cols = [0, 202, 240, 305, 379, 467, 540]
        box(0, y, w, 17, BLUE, "#EAF1F9")
        for i, title in enumerate(
            ["Contents", "Qty", "g / unit", "Value (USD)", "HS tariff no.", "Origin"]
        ):
            label(cols[i] + 5, y + 11, title, 8, True, BLUE, cols[i + 1] - cols[i] - 9)
        y += 17
        box(0, y, w, step * rows)
        for x in cols[1:-1]:
            line(x, y - 17, x, y + step * rows)
        if item.qty:
            label(5, y + 18, item.description, 9, True, INK, 192)
            for i, value in enumerate(
                [item.qty, item.grams or "-", usd(item.cents), item.hs, item.origin], 1
            ):
                label(
                    cols[i + 1] - 6,
                    y + 18,
                    value,
                    9,
                    False,
                    INK,
                    cols[i + 1] - cols[i] - 11,
                    True,
                )
        y += step * rows
        box(0, y, w, 20, RULE, "#EDF2F7")
        label(5, y + 13, "TOTAL   /   ALL GOODS", 8, True)
        for pos, val in [(234, item.qty), (373, usd(item.cents))]:
            label(pos, y + 13, val, 9, True, INK, 57 if pos != 234 else 31, True)
        label(389, y + 13, p.category.upper() + "  /  USD", 8, True)
        return y + 20

    def invoice_table(y, rows, start, last):
        step = 42 if detailed else 24
        cols = [0, 24, 245, 281, 334, 401, 479, 540]
        heading = "Description / Product identifiers" if show_product_ids else "Description / Part number"
        if detailed:
            heading = "Description of goods"
        headings = ["#", heading, "Qty", "Net (g)", "Value (USD)", "HS tariff no.", "Origin"]
        box(0, y, w, 17, BLUE, "#EAF1F9")
        for i, heading in enumerate(headings):
            label(cols[i] + 5, y + 11, heading, 8, True, BLUE, cols[i+1] - cols[i] - 9)
        y += 17
        for n, item in enumerate(rows):
            top_y = y + n * step
            if n % 2:
                box(0, top_y, w, step, RULE, "#F6F9FC")
            line(0, top_y, w, top_y)
            label(5, top_y + 15, start + n + 1, 8, False, BLUE, 14)
            label(29, top_y + (12 if detailed else 10), item.description, 8.5, True, INK, 211)
            if detailed:
                # Match the identifiers submitted to each carrier, including repeated parts.
                ids = fedex_products[start + n] if fedex_products else item.product_ids
                # A second band spans the full line, leaving space for long SKUs.
                line(24, top_y + 17, w, top_y + 17)
                for key, title, x, width in (
                    ("mpid", "M-PID  /  Merchant SKU", 29, 208),
                    ("nspid", "NS-PID  /  Manufacturer part number", 250, 198),
                    ("spid", "S-PID  /  Standard", 460, 75),
                ):
                    label(x, top_y + 26, title, 7, True, BLUE, width)
                    label(x, top_y + 37, ids[key], 8.5, False, INK, width)
                for x in (245, 455):
                    line(x, top_y + 17, x, top_y + step)
                for x in cols[2:-1]:
                    line(x, top_y, x, top_y + 17)
            elif show_product_ids:
                ids = item.product_ids
                for key, x, offset, width in (
                    ("mpid", 29, 19, 58), ("nspid", 111, 21, 60), ("spid", 199, 17, 24),
                ):
                    label(x, top_y + 20, key, 6.7, True, BLUE, offset - 2)
                    label(x + offset, top_y + 20, ids[key], 7.4, False, INK, width)
            else:
                label(29, top_y + 20, item.part, 8, False, BLUE, 211)
            values = [item.qty, item.grams or "-", usd(item.cents), item.hs, item.origin]
            for i, value in enumerate(values, 2):
                if value:
                    label(cols[i+1] - 5, top_y + (12 if detailed else 15), value, 9, False, INK,
                          cols[i+1] - cols[i] - 10, True)
        bottom = y + step * len(rows)
        for x in cols:
            line(x, y - 17, x, y if detailed and x not in (0, 24, w) else bottom)
        box(0, bottom, w, 20, RULE, "#EAF1F9")
        label(5, bottom + 13, "TOTAL   /   ALL GOODS" if last else "PAGE SUBTOTAL", 8, True)
        goods = p.items if last else rows
        totals = [sum(i.qty for i in goods), sum(i.grams for i in goods), usd(sum(i.cents for i in goods))]
        for i, value in enumerate(totals, 2):
            label(cols[i+1] - 5, bottom + 13, value, 9, True, INK, cols[i+1] - cols[i] - 10, True)
        purpose = fedex_purpose.replace("_", " ") if fedex_terms else p.category.upper()
        label(410, bottom + 13, purpose + "  /  USD", 8, True, width=w - 415)
        if last and shipping_cents is not None:
            for title, value, fill in (
                ("Shipping", shipping_cents, WHITE),
                ("INVOICE TOTAL", p.total + shipping_cents, "#EAF1F9"),
            ):
                bottom += 20
                box(0, bottom, w, 20, RULE, fill)
                label(5, bottom + 13, title, 9, True, BLUE)
                label(cols[5] - 5, bottom + 13, usd(value), 10, True, INK, 135, True)
                label(410, bottom + 13, "USD", 8, True)
        return bottom + 20

    legacy = None
    if legacy_hs is not None:
        origins = {i.origin for i in p.items}
        legacy = LegacyRow(
            legacy_hs, p.quantity, (p.gross + p.quantity // 2) // p.quantity if p.quantity else 0,
            p.total, next(iter(origins)) if len(origins) == 1 else "",
        )
    if not fedex_terms and not invoice_only:
        draw_label(c, p, sender, reference, stamp, receipt, destination, postpaid, production,
                   legacy=legacy, link_invoice=not label_only, label_format=label_format,
                   invoice_number=invoice_number, hide_postage=hide_postage)
    if label_only:
        c.save()
        return data.getvalue()
    per_page = 9 if detailed else 15
    if detailed and not production:
        per_page -= 1  # Keep the signature clear of the test banner.
    if shipping_cents is not None:
        per_page -= 1 if detailed else 2  # Reserve two rows above the signature.
    pages = 1 if legacy else max(1, (len(p.items) + per_page - 1) // per_page)
    c.bookmarkPage("invoice")
    for page in range(pages):
        start = page * per_page
        if not production:
            test(0)
        label(0, 58, "COMMERCIAL INVOICE", 20, True, BLUE)
        number = invoice_number or track or reference.split()[-1]
        label(540, 45, service + "     /     Invoice No. " + number, 10, True, INK, 230, True)
        label(540, 60, f"{invoice_date or stamp}     /     {page + 1} of {pages}", 9, False, INK, 230, True)
        shipment_id = "AWB " + (track or "-") if detailed else "Reference   " + reference
        label(0, 80, shipment_id, 10, True, INK, 270)
        if p.tax_id:
            label(540, 80, "Tax ID   " + p.tax_id, 9, False, INK, 240, True)
        address(0, 94, sender, True)
        address(270, 94, p.recipient, False)
        end = legacy_table(226, legacy) if legacy else invoice_table(
            226, p.items[start:start + per_page], start, page + 1 == pages
        )
        label(
            0,
            end + 23,
            f"Gross weight   {gross}       /       {package_info}       /       Packages   1",
            10,
            True,
        )
        if fedex_terms:
            label(0, end + 43, "Incoterms   /   " + fedex_terms, 9, True, BLUE, 210)
        elif postpaid:
            label(0, end + 43, "Postage   /   Postpaid by contract", 9, True, BLUE, 210)
        if p.export_required:
            export = p.export_number or "Required"
            label(540, end + 43, "Export declaration   /   " + export, 9, True, BLUE, 315, True)
        label(0, end + 66, "I certify that the information in this invoice is true and correct.", 9)
        line(0, end + 99, 260, end + 99)
        label(0, end + 112, "Authorised signature and date", 8, True, BLUE)
        if not production:
            test(743)
        c.showPage()
    c.save()
    return data.getvalue()
