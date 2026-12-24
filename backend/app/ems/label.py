"""EMS forms. Coordinates in points from the top left."""

import re
from pathlib import Path
from typing import Literal

from reportlab.graphics.barcode.code128 import Code128
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import inch, mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from app.ems.koreapost import valid_track
from app.ems.parcel import Exporter, Parcel, Sender, usd

FONT_FILE = Path("/usr/share/fonts/truetype/nanum/NanumGothic.ttf")
if FONT_FILE.is_file():
    FONT = "NanumGothic"
    pdfmetrics.registerFont(TTFont(FONT, str(FONT_FILE)))
else:
    # Development outside the API image. Production embeds the Korean glyphs.
    FONT = "HYSMyeongJo-Medium"
    pdfmetrics.registerFont(UnicodeCIDFont(FONT))

BLACK = "#000000"
BLUE = "#2525EB"
TEST = "#9A312A"
HEIGHT = A4[1]
LABEL_SIZE = (4 * inch, 6 * inch)
LabelFormat = Literal["a4", "label_printer", "small_label"]
SMALL_LABEL_SIZE = (107.1 * mm, 271.2 * mm)
LABEL_SIZES = {"a4": A4, "label_printer": LABEL_SIZE, "small_label": SMALL_LABEL_SIZE}


def street(a):
    parts = []
    for value in (a.street, a.city, a.region):
        if value and (not parts or parts[-1].casefold() != value.casefold()):
            parts.append(value)
    return ", ".join(parts)


class Sheet:
    def __init__(self, canvas: Canvas, production: bool = False, *, height=HEIGHT):
        self.production = production
        self.height = height
        self.c = canvas
        self.c.setLineWidth(0.9)
        self.c.setStrokeColor(BLACK)

    def line(self, x, y, x2, y2):
        self.c.line(x, self.height - y, x2, self.height - y2)

    def rect(self, left, top, right, bottom):
        self.c.rect(left, self.height - bottom, right - left, bottom - top)

    def text(self, x, y, value, size, width, *, center=False, color=BLACK, bold=False):
        value = str(value).replace("\n", " ").replace("\r", " ").strip()
        if not value:
            return
        c = self.c
        font = ("Helvetica-Bold" if bold else "Helvetica") if value.isascii() else FONT
        used = c.stringWidth(value, font, size)
        c.saveState()
        c.setFillColor(color)
        c.setFont(font, size)
        c.translate(x - min(width, used) / 2 if center else x, self.height - y)
        if used > width:
            c.scale(width / used, 1)
        c.drawString(0, 0, value)
        c.restoreState()

    def center(self, x, y, value, size, width, color=BLACK):
        self.text(x, y, value, size, width, center=True, color=color)

    def address(self, x, y, value, size, width, *, center_y=False, max_lines=6):
        # Wrap on spaces first, then split long tokens. Keep every address component.
        font = "Helvetica" if value.isascii() else FONT
        lines = []
        while value and len(lines) < max_lines:
            # Distribute very long addresses among the remaining lines.
            n = 1
            while n < len(value) and self.c.stringWidth(value[: n + 1], font, size) <= width:
                n += 1
            remaining = max_lines - len(lines)
            minimum = (len(value) + remaining - 1) // remaining
            n = max(n, minimum)
            if n < len(value):
                space = value.rfind(" ", 0, n + 1)
                if space >= minimum:
                    n = space
            lines.append(value[:n])
            value = value[n:].strip()
        step = size + 2
        if center_y:
            y -= max(0, len(lines) - 1) * step / 2
        for line in lines:
            self.text(x, y, line, size, width)
            y += step

    def barcode(self, track, cx, top, bottom, *, module=None, width=150):
        if not track:
            return
        code = Code128(track, quiet=False, barWidth=module or 1, barHeight=bottom - top)
        if module:
            width = code.width
        self.c.saveState()
        self.c.translate(cx - width / 2, self.height - bottom)
        if not module:
            self.c.scale(width / code.width, 1)
        code.drawOn(self.c, 0, 0)
        self.c.restoreState()

    def checkbox(self, x, y, checked):
        self.c.saveState()
        self.c.setLineWidth(0.35)
        self.rect(x, y, x + 7, y + 7)
        self.c.restoreState()
        if checked:
            self.center(x + 3.5, y + 5.8, "V", 6, 6)

    def thermal(self, sender, p, country, service, reference, created, receipt, track,
                gross, fee, postpaid, legacy, missing, invoice_no):
        """One monochrome address label and CN23, with no detachable A4 sections."""
        # Center the 283 × 424 pt layout on the physical 4 × 6 inch page.
        self.c.translate((LABEL_SIZE[0] - 283) / 2, -(LABEL_SIZE[1] - 424) / 2)
        mid = 283 / 2
        self.c.setLineWidth(0.7)
        self.text(10, 23, service, 16, 110, bold=True)
        self.center(179, 17, "KOREA POST" if self.production else "TEST", 9, 112)
        self.center(179, 26, created + " KST" if self.production else "NOT VALID FOR POSTING", 7, 112)
        self.text(241, 26, p.country, 20, 33, bold=True)
        self.line(10, 31, 273, 31)
        # 0.5 mm per narrow bar = 4 dots on an 8 dot/mm head. Keep both sides clear.
        self.barcode(track, mid, 37, 77, module=0.5 * mm)
        self.text(mid, 92, track or "PREVIEW", 14, 255, center=True, bold=True)
        self.center(mid, 102, reference, 7, 260)

        self.rect(10, 107, 273, 247)
        self.line(10, 166, 273, 166)
        self.text(14, 117, "FROM", 7, 24, bold=True)
        self.text(43, 117, sender.name, 8, 131, bold=True)
        self.text(178, 117, sender.phone, 7, 91)
        if isinstance(sender, Exporter):
            self.text(14, 126, "REG NO: " + sender.registration, 7, 126)
            if sender.mobile and sender.mobile != sender.phone:
                self.text(145, 126, "MOB: " + sender.mobile, 7, 124)
            self.address(14, 135, street(sender), 7, 255, max_lines=3)
        else:
            self.address(14, 127, street(sender), 7, 255, max_lines=4)
        self.text(14, 163, sender.postal + "  REP. OF KOREA", 7, 94, bold=True)
        self.text(111, 163, sender.email, 7, 158)
        r = p.recipient
        self.text(14, 179, "TO", 10, 20, bold=True)
        self.text(36, 179, r.name, 11, 233, bold=True)
        self.text(14, 190, r.phone, 8, 95)
        self.text(113, 190, r.email, 7, 156)
        self.address(14, 201, street(r), 9, 255, max_lines=4)
        self.text(14, 244, r.postal, 10, 93, bold=True)
        self.text(110, 244, country, 10, 159, bold=True)

        self.text(10, 259, "CN23", 10, 29, bold=True)
        self.text(43, 259, "Customs declaration", 8, 74)
        self.text(120, 259, p.category, 8, 65, bold=True)
        self.text(188, 259, "Export: " + ("YES" if p.export_required else "NO"), 8, 85)
        columns = [10, 109, 134, 168, 208, 252, 273]
        headings = ("Contents", "Qty", "g / pc" if legacy else "Net g", "USD", "HS code", "COO")
        self.rect(10, 263, 273, 336)
        self.line(10, 275, 273, 275)
        for i, heading in enumerate(headings):
            x, right = columns[i:i + 2]
            if i:
                self.line(x, 263, x, 336)
            self.center((x + right) / 2, 272, heading, 7, right - x - 2)
        for n, item in enumerate([legacy] if legacy else p.items[:4]):
            y = 275 + 15.25 * n
            if n:
                self.line(10, y, 273, y)
            self.address(12, y + 9.8, item.description, 6.4, 95, max_lines=2, center_y=True)
            for i, value in enumerate((item.qty, item.grams or "", usd(item.cents),
                                       item.hs, item.origin), 1):
                x, right = columns[i:i + 2]
                self.center((x + right) / 2, y + 10, value, 7, right - x - 3)
        self.text(10, 347, f"TOTAL   {p.quantity} pcs   /   USD {usd(p.total)}", 8, 145, bold=True)
        self.text(158, 347, f"Gross   {gross}", 8, 115, bold=True)
        if not legacy:
            self.text(10, 358, f"See Commercial Invoice {invoice_no}   /   {len(p.items)} lines", 8, 263)
        self.line(10, 363, 273, 363)
        if fee is not None:
            self.text(10, 374, "Postage   " + fee, 8, 111)
        if postpaid:
            self.text(124, 374, "POSTPAID / 요금후납", 8, 105)
        self.text(10, 385, f"Office   {receipt.get('office_code', '')}  {receipt.get('office', '')}", 7, 170)
        self.text(185, 385, "Exchange   " + receipt.get("exchange", ""), 7, 88)
        self.text(10, 397, "Sender signature", 7, 67)
        self.text(80, 397, sender.name, 8, 189)
        if not p.quantity or missing or not p.gross:
            self.text(10, 412, "CHECK INVOICE QUANTITY AND WEIGHT", 8, 263, bold=True)
        else:
            self.line(10, 414, 273, 414)

    def parties(self, sender, p, country):
        r = p.recipient
        self.rect(27.5, 112.5, 568, 280)
        for x in (54.5, 283, 309):
            self.line(x, 112.5, x, 280)
        for x, end, rows in [(54.5, 283, (129.5, 149)), (309, 568, (126.5, 151))]:
            for y in rows:
                self.line(x, y, end, y)
        for x, en, ko in ((41, "From", "보내는 사람"), (296, "To", "받는 사람")):
            self.center(x, 154.5, en, 10, 24)
            for i, char in enumerate(ko):
                self.center(x, 180.5 + i * 13, char, 10, 20)
        for a, x, dx, tel, name, addr, mail, width in (
            (sender, 59.5, 93, 123.5, 142.5, 158, 253, 185),
            (r, 314, 351, 122, 142.5, 160.5, 259.5, 212),
        ):
            for y, title in (
                (tel, "Tel. No."),
                (name, "Name"),
                (addr, "Address"),
                (mail, "e-mail"),
            ):
                self.text(x, y, title, 8, 32, color=BLUE)
            self.text(dx, tel, a.phone, 10, width)
            self.text(dx, name, a.name, 10, width)
            if isinstance(a, Exporter):
                self.address(x, addr + 14, street(a), 10, dx + width - x, max_lines=5)
                self.text(x, 232, "REG NO:", 7, 32, color=BLUE)
                self.text(dx, 232, a.registration, 9, width)
                if a.mobile and a.mobile != a.phone:
                    self.text(x, 242, "Mobile", 8, 32, color=BLUE)
                    self.text(dx, 242, a.mobile, 9, width)
            else:
                self.address(x, addr + 14, street(a), 10, dx + width - x)
            self.text(dx, mail, a.email, 8, width)
        self.center(
            169,
            263.5,
            "※작성된 개인정보는 사전통관정보제공 시행국가에 전자적으로 전송됩니다.",
            6,
            220,
            "#238752",
        )
        self.center(136, 277, " ".join(sender.postal), 10, 108)
        self.text(202, 277, "Rep. of KOREA", 10, 77, color=BLUE)
        self.text(312, 275, "Postal code", 8, 45, color=BLUE)
        self.center(393, 276, r.postal, 10, 65)
        self.text(430, 275, "Country", 8, 31, color=BLUE)
        self.text(463, 275, country, 10, 101)

    def customs(self, p, sender, invoice_no, link_invoice, legacy):
        self.rect(27.5, 280, 357, 408)
        self.line(27.5, 299.5, 357, 299.5)
        self.line(27.5, 313.5, 357, 313.5)
        self.line(27.5, 372, 357, 372)
        self.center(81, 288.5, "Customs Declaration", 9, 105)
        self.center(81, 297, "세관신고서", 8, 100)
        self.text(331, 293, "CN23", 9, 24)
        if legacy is None:
            self.center(227, 288, f"See Commercial Invoice {invoice_no}", 7.5, 194, color=BLUE)
            self.center(
                227, 296, f"{len(p.items)} lines  /  {p.quantity} pcs  /  USD {usd(p.total)}",
                6.5, 194,
            )
            if link_invoice:
                self.c.linkRect("Commercial Invoice", "invoice", (129, HEIGHT-299, 326, HEIGHT-281),
                                relative=0, thickness=0)
        columns = [27.5, 139, 168, 207.5, 248, 298.5, 357]
        headings = [
            ("Contents 내용품명", "(반드시 영문으로 구체적으로 기재)"),
            ("Quantity", "(개수)"),
            ("Net Weight", "(g / pc)" if legacy else "(g / line)"),
            ("Value", "(가격:US$)"),
            ("HS Tariff", "Number(Hs)"),
            ("Country of", "Origin(생산지)"),
        ]
        for i, (en, ko) in enumerate(headings):
            x, right = columns[i : i + 2]
            if i:
                self.line(x, 299.5, x, 372)
            self.center((x + right) / 2, 305.6, en, 6, right - x - 2)
            self.center((x + right) / 2, 311.8, ko, 6, right - x - 2)
        self.c.saveState()
        self.c.setDash(4, 2)
        self.c.setLineWidth(0.45)
        for y in (328.2, 342.8, 357.4):
            self.line(27.5, y, 357, y)
        self.c.restoreState()
        rows = [legacy] if legacy else p.items[:4]
        for n, item in enumerate(rows):
            y = 323.2 + n * 14.6
            name = item.description
            if self.c.stringWidth(name, "Helvetica", 7.5) <= 113:
                self.text(29.5, y, name, 7.5, 107)
            else:
                middle = len(name) // 2
                cut = min((i for i, ch in enumerate(name) if ch == " " and abs(i-middle) <= 8),
                          key=lambda i: abs(i-middle), default=middle)
                self.text(29.5, y - 4.1, name[:cut], 6, 107)
                self.text(29.5, y + 2.4, name[cut:], 6, 107)
            for i, v in enumerate(
                (item.qty, item.grams or "", usd(item.cents), item.hs, item.origin), 1
            ):
                x, right = columns[i : i + 2]
                self.center((x + right) / 2, y, v, 7, right - x - 3)
        self.line(248, 372, 248, 408)
        for y in (384, 396):
            self.line(27.5, y, 248, y)
        for x, title, selected in (
            (30, "Sample 상품견본", p.category == "Sample"),
            (90, "Gift 선물", False),
            (131, "Merchandise 상품", p.category == "Merchandise"),
            (210, "수출면장건", p.export_required),
        ):
            self.checkbox(x, 375, selected)
            self.text(x + 10, 380, title, 5.3, 26 if x == 210 else 47)
        self.center(101, 392, "순번(Specify each shipment. Shipment No.)", 6, 142)
        self.center(101, 404, "총물수(Total item quantity)", 6, 142)
        self.center(193, 392, "(         )번째", 6, 50)
        self.center(193, 404, "(         )개", 6, 50)
        self.center(302.5, 379, "Signature 발송인 서명(세관신고서,", 6, 105)
        self.center(302.5, 387, "보험이용여부,받는사람 전화번호 기재필)", 6, 105)
        self.center(302.5, 401, sender.name, 7, 104)

    def postage(self, p, gross, fee, office, postpaid, exchange=""):
        self.rect(357, 280, 568, 408)
        self.line(459.5, 280, 459.5, 408)
        for y in (299.5, 316):
            self.line(357, y, 568, y)
        for y in (339, 372):
            self.line(357, y, 459.5, y)
        for y in (337, 350, 380):
            self.line(459.5, y, 568, y)
        self.center(383, 288, "Actual Weight", 6, 48)
        self.center(383, 296, "실제중량", 6, 48)
        self.center(434, 293, gross, 10, 46)
        if fee is not None:
            self.center(481, 288, "Postage", 6, 37)
            self.center(481, 296, "우편요금", 6, 37)
            self.center(534, 293, fee, 8, 62)
        self.center(383, 306, "Volume Weight", 6, 48)
        self.center(383, 313.5, "부피중량", 6, 48)
        self.center(514, 306, "가로*세로*높이(cm)", 6, 100)
        volume = p.length * p.width * p.height
        if volume:
            self.center(434, 311, f"{(volume + 5) // 6} g", 10, 46)
            self.center(514, 314, f"{p.length} * {p.width} * {p.height}", 6, 100)
        else:
            self.center(514, 314, "PENDING", 6, 100)
        self.center(408, 321.5, "Guarantee Service", 6, 98)
        self.center(408, 329.5, "배달보장서비스(도착국가기준)", 6, 98)
        self.center(408, 337, "(신청시 인터넷우체국 확인가능)", 5.8, 98)
        self.center(408, 346.5, "요금납부방법 및 기타", 6, 98)
        self.checkbox(371, 349, False)
        self.text(383, 355, "현금수납(     감액 시 표시 )", 6, 73)
        self.checkbox(371, 358, postpaid)
        self.text(383, 364, "요금후납", 6, 65)
        self.center(408, 379, "보험이용여부(음식물, 전자제품 불가)", 6, 98)
        self.center(408, 387, "(Shipping insurance)", 6, 98)
        self.checkbox(381, 394, False)
        self.text(396, 400, "YES", 6, 20)
        self.checkbox(423, 394, True)
        self.text(438, 400, "NO", 6, 18)
        self.center(488, 324.5, "Country code", 6, 52)
        self.center(488, 332.5, "도착국명 약호", 6, 52)
        for i, x in enumerate((517, 543)):
            self.line(x, 316, x, 337)
            self.center(x + 12.5, 331, p.country[i : i + 1], 13, 22)
        self.text(470, 345, "교환국 코드", 7, 43)
        self.center(540, 345, exchange, 8, 48)
        self.center(514, 357, "Signature 담당자서명", 6, 103)
        self.center(514, 372.5, office, 8, 100)
        self.center(514, 389, "보험가액(Insurance value)", 6, 103)

    def receipt(self, x, date, track, sender, country, gross, fee, recipient):
        self.rect(x, 432, x + 238, 746)
        self.line(x + 68, 460, x + 68, 699)
        for y in (460, 488.5, 517, 545.5, 573, 601, 624, 699):
            self.line(x, y, x + 238, y)
        self.center(x + 65, 450, "영수증", 11, 60)
        self.center(x + 150, 450, f"( {date} )", 11, 124)
        if not self.production:
            self.center(x + 217, 450, "TEST", 8, 35, TEST)
        for y, label, value in [
            (478, "등기번호", track),
            (506.5, "발송인명", sender.name),
            (535, "국가명", country),
            (563, "중량", gross),
            (591, "우편요금", fee),
            (616, "수취인명", recipient.name),
        ]:
            self.text(x + 7, y, label, 11, 57)
            self.text(x + 75, y, value, 10 if y == 616 else 11, 158)
        self.text(x + 7, 665.5, "수취인주소", 11, 57)
        self.address(x + 75, 665, street(recipient), 9, 158, center_y=True)
        self.barcode(track, x + 119, 706, 739)

    def stub(self, date, time, track, sender, recipient, country, gross, fee):
        for x in (183, 408, 492):
            self.line(x, 774, x, 826)
        self.line(21, 800, 183, 800)
        self.line(408, 800, 575, 800)
        for y, ko, en, name in (
            (783.5, "보내는 사람", "FROM", sender.name),
            (809.5, "받는 사람", "TO", recipient.name),
        ):
            self.center(44, y, ko, 8, 45)
            self.center(44, y + 11, f"({en})", 8, 45)
            self.text(73.5, y + 6, name, 8, 106)
        self.barcode(track, 295.5, 774, 810)
        self.center(295.5, 823, track, 12, 152)
        if not self.production:
            self.center(385, 794, "TEST", 8, 28, TEST)
        for x, rows in (
            (450, ("Country", country, date, time)),
            (533, ("Weight", gross, "Postage", fee.replace(",", ""))),
        ):
            for y, v in zip((783.5, 796, 809.5, 822.5), rows):
                self.center(x, y, v, 8 if v == country else 9, 78)


class SmallLabel(Sheet):
    """One perforated EMS form. Positions in mm from the top left of the print template."""

    def put(self, x, y, value, size, width, *, center=True, color=BLACK, bold=False):
        self.text(x * mm, y * mm, value, size, width * mm, center=center, color=color, bold=bold)

    def edge(self, x, y, x2, y2):
        self.line(x * mm, y * mm, x2 * mm, y2 * mm)

    def main(self, sender, p, country, service, reference, created, receipt, track,
             gross, fee, postpaid, legacy, missing, invoice_no):
        # The waybill ends at 163.6 mm. Leave the gap before the detachable receipts empty.
        self.put(13.8, 9.2, service, 8, 17, bold=True)
        self.put(54.3, 9.5, track or "PREVIEW", 12, 64)
        self.barcode(track, 54.3 * mm, 10.5 * mm, 21.6 * mm, width=56 * mm)
        self.put(13.8, 20.2, "Item No.", 5.3, 15)
        self.put(13.8, 22.7, "우편물 번호", 5.3, 15)
        if self.production:
            self.put(126.1, 9.5, reference, 7, 74)
        else:
            self.put(126.1, 9.5, "TEST / NOT VALID FOR POSTING", 8, 74, color=TEST, bold=True)
        if not p.quantity or missing or not p.gross:
            self.put(126.1, 13.6, "CHECK INVOICE QUANTITY AND WEIGHT", 7, 74, color=TEST)
        self.rect(88.6 * mm, 16.2 * mm, 163.6 * mm, 24.2 * mm)
        self.edge(129.2, 16.2, 129.2, 24.2)
        self.edge(88.6, 20.4, 163.6, 20.4)
        self.put(108.9, 19.1, "Prepared (KST) 작성일시", 7, 39)
        self.put(146.4, 19.1, created, 7.3, 33)
        self.put(108.9, 23.2, "Post office code 우편용국기호", 6.9, 39)
        self.put(146.4, 23.2, receipt.get("office_code", ""), 7.1, 33)

        # Map the shared A4 address and CN23 grids to the physical waybill boundaries.
        c = self.c
        c.saveState()
        c.translate(5 * mm, self.height - 24.2 * mm)
        c.scale(158.6 * mm / (568 - 27.5), 46.25 * mm / (280 - 112.5))
        c.translate(-27.5, 112.5 - self.height)
        self.parties(sender, p, country)
        c.restoreState()
        c.saveState()
        c.translate(5 * mm, self.height - 70.45 * mm)
        c.scale(158.6 * mm / (568 - 27.5), 35.8 * mm / (408 - 280))
        c.translate(-27.5, 280 - self.height)
        self.customs(p, sender, invoice_no, False, legacy)
        self.postage(p, gross, fee, receipt.get("office", ""), postpaid, receipt.get("exchange", ""))
        c.restoreState()

    def slip(self, top, created, track, sender, country, gross, fee, recipient):
        self.c.saveState()
        self.c.translate(168 * mm, -top * mm)
        self.rect(0, 0, 73.2 * mm, 49.4 * mm)
        self.edge(13.8, 5, 13.8, 41.6)
        for y in (5, 9.4, 14, 18.6, 23, 27.2, 31.6, 41.6):
            self.edge(0, y, 73.2, y)
        if not self.production:
            self.put(7.5, 3.8, "TEST", 7, 12, color=TEST, bold=True)
        self.put(21, 3.8, "영수증", 9.4, 14)
        self.put(46, 3.8, f"( {created} )", 9.4, 35)
        for y, title, value in (
            (8, "등기번호", track), (12.6, "발송인명", sender.name),
            (17.2, "국가명", country), (21.6, "중량", gross),
            (26, "우편요금", fee), (30.4, "수취인명", recipient.name),
        ):
            self.put(6.9, y, title, 6.8, 12.5)
            self.put(16.1, y, value, 8, 56.2, center=False)
        self.put(6.9, 37.5, "수취인주소", 6.8, 12.5)
        self.address(16.1 * mm, 37.4 * mm, street(recipient), 6.5, 56 * mm,
                     center_y=True, max_lines=3)
        self.barcode(track, 37.6 * mm, 42.1 * mm, 48.95 * mm, width=45 * mm)
        self.c.restoreState()

    def side_stub(self, date, time, track, sender, recipient, country, gross, fee):
        self.c.saveState()
        self.c.translate(246.6 * mm, self.height - 107.6 * mm)
        self.c.rotate(90)
        self.c.translate(0, -self.height)
        self.edge(0, 9.6, 100.2, 9.6)
        for x in (29, 48.6, 64.8, 84, 100.2):
            self.edge(x, 0, x, 24 if x in (29, 100.2) else 9.6)
        self.put(14.5, 2.4, "보내는 사람 (FROM)", 6, 27)
        self.put(14.5, 7, sender.name, 7, 27)
        self.put(14.5, 12.7, "받는 사람 (TO)", 6, 27)
        self.put(14.5, 16.6, recipient.name, 7, 27)
        if not self.production:
            self.put(14.5, 21.2, "TEST", 7.2, 17, color=TEST, bold=True)
        for x, title, value in (
            (38.8, "Country", country), (56.7, "Weight", gross),
            (74.4, date, time), (92.1, "Postage", fee),
        ):
            self.put(x, 2.8, title, 6.5, 15)
            self.put(x, 7.1, value, 6.8, 15)
        self.barcode(track, 64.6 * mm, 10.5 * mm, 19 * mm, width=60 * mm)
        self.put(64.6, 22.8, track, 10.7, 60)
        self.c.restoreState()


def draw_label(
    canvas: Canvas,
    p: Parcel,
    sender: Sender,
    reference: str,
    stamp: str,
    receipt: dict,
    country: str,
    postpaid: bool,
    production: bool = False,
    *,
    legacy=None,
    link_invoice=False,
    label_format: LabelFormat = "a4",
    invoice_number: str = "",
    hide_postage: bool = False,
):
    track = receipt.get("tracking", "")
    if not valid_track(p.service, track, production=production):
        if production:
            raise ValueError("Missing or invalid production tracking")
        track = ""
    invoice_no = invoice_number or track or reference.split()[-1]
    date, _, time = stamp.partition(" ")
    date = date.replace("-", ".") + "."
    created = f"{date}  {time[:5]}".strip()
    gross = f"{p.gross} g" if p.gross else "PENDING"
    amount = str(receipt.get("fee", ""))
    fee = f"{int(amount):,} 원" if re.fullmatch(r"[0-9]{1,15}", amount) else ""
    # Both detachable receipts always show the paid amount, even on a postage-free AWB.
    main_fee = None if hide_postage else fee
    stub_fee = "" if hide_postage else fee
    service = "EMS Premium" if p.service == "32" else "EMS"
    missing = not legacy.grams if legacy else any(not i.grams for i in p.items)
    if label_format == "small_label":
        # Feed the address end first. Centre the template's printed bounds on the
        # perforated stock, preserving all distances in mm without scaling the page.
        width, height = SMALL_LABEL_SIZE
        canvas.translate(width / 2, height / 2)
        canvas.rotate(-90)
        canvas.translate(-137.8 * mm, 56.5 * mm)
        sheet = SmallLabel(canvas, production, height=0)
        sheet.main(sender, p, country, service, reference, created, receipt, track,
                   gross, main_fee, postpaid, legacy, missing, invoice_no)
        for top in (7.2, 57.8):
            sheet.slip(top, created, track, sender, country, gross, fee, p.recipient)
        sheet.side_stub(date, time[:5], track, sender, p.recipient, country, gross, stub_fee)
        canvas.showPage()
        return
    if label_format == "label_printer":
        sheet = Sheet(canvas, production, height=LABEL_SIZE[1])
        sheet.thermal(sender, p, country, service, reference, created, receipt, track,
                      gross, main_fee, postpaid, legacy, missing, invoice_no)
        canvas.showPage()
        return
    sheet = Sheet(canvas, production)
    mode = "KOREA POST DEV" if track else "PREVIEW"
    sheet.text(
        27.5,
        23,
        f"KOREA POST   /   {service}" if production
        else f"{service}   /   TEST   /   {mode}   /   NOT VALID FOR POSTING",
        11 if production else 8,
        306,
        color=BLUE if production else TEST,
    )
    sheet.text(348, 23, reference, 8, 219)
    if not p.quantity or missing or not p.gross:
        sheet.text(326, 51, "CHECK INVOICE QUANTITY AND WEIGHT", 8, 235, color=TEST)
    sheet.center(194.5, 54, track or "PREVIEW", 18, 180)
    sheet.center(53.5, 86, "Item No.", 7, 45)
    sheet.center(53.5, 96, "우편물 번호", 7, 45)
    sheet.barcode(track, 194.5, 65.5, 102)
    sheet.rect(309, 74, 568, 112.5)
    sheet.line(439, 74, 439, 112.5)
    sheet.line(309, 93.5, 568, 93.5)
    sheet.center(374, 86, "Prepared (KST) 작성일시", 7, 124)
    sheet.center(503, 86.5, created, 8, 124)
    sheet.center(374, 105, "Post office code 우편용국기호", 7, 124)
    sheet.center(503, 105.5, receipt.get("office_code", ""), 8, 124)
    sheet.parties(sender, p, country)
    sheet.customs(p, sender, invoice_no, link_invoice, legacy)
    sheet.postage(p, gross, main_fee, receipt.get("office", ""), postpaid, receipt.get("exchange", ""))
    canvas.saveState()
    canvas.setDash(2, 2)
    sheet.line(21, 416, 574, 416)
    canvas.restoreState()
    for x in (53.5, 307.5):
        sheet.receipt(
            x, created, track, sender, country, gross if p.gross else "", fee, p.recipient
        )
    sheet.stub(date, time[:5], track, sender, p.recipient, country, gross if p.gross else "", stub_fee)
    canvas.showPage()
