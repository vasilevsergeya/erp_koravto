"""Vector EMS non-document label + CN23 and a complete commercial invoice."""

import re
import unicodedata
from io import BytesIO

from iso3166 import countries_by_alpha2
from reportlab.graphics.barcode.code39 import Standard39
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen.canvas import Canvas

from app.ems.parcel import Parcel, Sender, usd

BLUE = "#173E7D"
ORANGE = "#BD460B"
INK = "#142237"
RULE = "#97A7BA"
WHITE = "#ffffff"


def render(p: Parcel, sender: Sender, reference: str, stamp: str, receipt: dict) -> bytes:
    data = BytesIO()
    c = Canvas(data, pagesize=A4, pageCompression=1)
    c.setTitle("TEST - EMS / CN23 / Commercial invoice")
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

    def table(y, items, rows, step):
        cols = [0, 202, 240, 305, 379, 467, 540]
        box(0, y, w, 17, BLUE, "#EAF1F9")
        for i, title in enumerate(
            ["Contents / Part number", "Qty", "Net (g)", "Value (USD)", "HS tariff no.", "Origin"]
        ):
            label(cols[i] + 5, y + 11, title, 8, True, BLUE, cols[i + 1] - cols[i] - 9)
        y += 17
        box(0, y, w, step * rows)
        for x in cols[1:-1]:
            line(x, y - 17, x, y + step * rows)
        for n in range(rows):
            if n:
                line(0, y + n * step, w, y + n * step)
            if n >= len(items):
                continue
            item = items[n]
            start = y + n * step
            label(5, start + 10, item.description, 8.5, True, INK, 192)
            label(5, start + 20, item.part, 7.5, False, BLUE, 192)
            for i, value in enumerate(
                [item.qty, item.grams * item.qty, usd(item.cents), item.hs, item.origin], 1
            ):
                label(
                    cols[i + 1] - 6,
                    start + 15,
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
        for pos, val in [(234, sum(i.qty for i in p.items)), (299, p.net), (373, usd(p.total))]:
            label(pos, y + 13, val, 9, True, INK, 57 if pos != 234 else 31, True)
        label(389, y + 13, "MERCHANDISE  /  USD", 8, True)
        return y + 20

    test(0)
    box(0, 27, 235, 57, BLUE, BLUE)
    label(7, 53, service, 23, True, WHITE)
    label(8, 70, "KOREA POST    /    NON-DOCUMENT", 10, True, WHITE)
    box(235, 27, 305, 57, BLUE)
    if track:
        # The printed Korean EMS form uses start/stop stars (Code 39).
        barcode = Standard39(track, checksum=0, barWidth=0.98, barHeight=30, quiet=True)
        barcode.drawOn(c, left + 235 + (305 - barcode.width) / 2, top - 63)
        label(320, 78, track, 12, True)
    else:
        label(254, 58, "NO TRACKING NUMBER   /   PREVIEW ONLY", 11, True, ORANGE)
    address(0, 84, sender, True)
    address(270, 84, p.recipient, False)
    band(
        0,
        202,
        w,
        "CUSTOMS DECLARATION     /     CN23                          [X]  Merchandise             [ ]  Sample             [ ]  Gift",
    )
    end = table(217, p.items[:4], 4, 25)
    label(
        4,
        end + 13,
        "All contents listed on the attached commercial invoice."
        if len(p.items) > 4
        else "All contents listed above.",
        8,
        True,
    )
    label(536, end + 13, "Reference   " + reference, 8, True, BLUE, 240, True)
    band(0, end + 20, 268, "INSURANCE    /    [X] NO")
    band(268, end + 20, 272, "RECEPTION    /    POST OFFICE", ORANGE)
    box(0, end + 35, w, 60)
    line(268, end + 35, 268, end + 95)
    label(6, end + 48, "I certify that the information on this declaration is correct", 8)
    label(6, end + 59, "and the parcel contains no prohibited articles.", 8)
    label(6, end + 85, "Sender's signature and date", 8, True)
    line(124, end + 86, 260, end + 86)
    for n, v in enumerate(
        [
            f"Gross   {gross}      /      Dimensions   {dimensions}",
            "Office   " + receipt.get("office", "-"),
            "Receipt   " + receipt.get("receipt", "-"),
            "Postage   " + receipt.get("fee", "-") + " KRW",
        ]
    ):
        label(275, end + 48 + n * 13, v, 8.5, False, INK, 257)
    test(end + 101)
    line(0, end + 140, w, end + 140)
    label(0, end + 162, "Shipping details", 11, True, BLUE)
    label(0, end + 180, "Date   " + stamp + "     /     Reference   " + reference, 9)
    label(
        0,
        end + 197,
        "Attached invoice includes all "
        + str(len(p.items))
        + " line(s). No pickup has been requested.",
        9,
    )
    c.showPage()
    count = max(1, (len(p.items) + 11) // 12)
    for page in range(count):
        test(0)
        label(0, 58, "COMMERCIAL INVOICE", 20, True, BLUE)
        label(540, 45, service + "     /     " + (track or "PREVIEW"), 10, True, INK, 230, True)
        label(540, 60, f"{stamp}     /     {page + 1} of {count}", 9, False, INK, 230, True)
        label(0, 80, "Reference   " + reference, 10, True, INK, 270)
        if p.tax_id:
            label(540, 80, "Tax ID   " + p.tax_id, 9, False, INK, 240, True)
        address(0, 94, sender, True)
        address(270, 94, p.recipient, False)
        end = table(226, p.items[12 * page : 12 * page + 12], 12, 29)
        label(
            0,
            end + 23,
            f"Gross weight   {gross}       /       Dimensions   {dimensions}       /       Packages   1",
            10,
            True,
        )
        label(0, end + 47, "I certify that the information in this invoice is true and correct.", 9)
        line(0, end + 99, 260, end + 99)
        label(0, end + 112, "Authorised signature and date", 8, True, BLUE)
        test(743)
        c.showPage()
    c.save()
    return data.getvalue()
