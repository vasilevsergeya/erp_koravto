"""Vector EMS non-document label + CN23 and a complete commercial invoice."""

import re
import unicodedata
from io import BytesIO

from iso3166 import countries_by_alpha2
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen.canvas import Canvas

from app.ems.koreapost import POSTPAID, valid_track
from app.ems.label import draw_label
from app.ems.parcel import Parcel, Sender, usd

BLUE = "#173E7D"
ORANGE = "#BD460B"
INK = "#142237"
RULE = "#97A7BA"
WHITE = "#ffffff"


def render(
    p: Parcel,
    sender: Sender,
    reference: str,
    stamp: str,
    receipt: dict,
    *,
    label_only: bool = False,
    postpaid: bool = True,
    production: bool = False,
) -> bytes:
    if production and (
        not postpaid or receipt.get("prcpaymethcd") != POSTPAID
        or not valid_track(p.service, receipt.get("tracking", ""), production=True)
    ):
        raise ValueError("Unconfirmed Korea Post receipt")
    data = BytesIO()
    c = Canvas(data, pagesize=A4, pageCompression=1)
    title = "EMS / CN23" if production else "TEST - EMS / CN23"
    c.setTitle(title + ("" if label_only else " / Commercial invoice"))
    c.setAuthor("KORAVTO ERP")
    left = 27
    top = A4[1] - 30
    w = 540
    track = receipt.get("tracking", "")
    country = countries_by_alpha2.get(p.country)
    destination = country.name.upper() if country else p.country
    service = "EMS Premium" if p.service == "32" else "EMS"
    gross = f"{p.gross} g" if p.gross else "PENDING"
    dimensions = (
        f"{p.length} x {p.width} x {p.height} cm"
        if p.length and p.width and p.height
        else "PENDING"
    )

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
            part = street[:70]
            if len(street) > 70 and " " in part and len(street) < 160 and n == 0:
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

    def table(y):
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
        item = p.declaration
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

    draw_label(c, p, sender, reference, stamp, receipt, destination, postpaid, production)
    if label_only:
        c.save()
        return data.getvalue()
    if not production:
        test(0)
    label(0, 58, "COMMERCIAL INVOICE", 20, True, BLUE)
    label(540, 45, service + "     /     " + (track or "PREVIEW"), 10, True, INK, 230, True)
    label(540, 60, f"{stamp}     /     1 of 1", 9, False, INK, 230, True)
    label(0, 80, "Reference   " + reference, 10, True, INK, 270)
    if p.tax_id:
        label(540, 80, "Tax ID   " + p.tax_id, 9, False, INK, 240, True)
    address(0, 94, sender, True)
    address(270, 94, p.recipient, False)
    end = table(226)
    label(
        0,
        end + 23,
        f"Gross weight   {gross}       /       Dimensions   {dimensions}       /       Packages   1",
        10,
        True,
    )
    if postpaid:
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
