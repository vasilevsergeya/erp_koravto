"""Render the supplier copy from the saved request, without ERP-only fields."""

from io import BytesIO

from xlsxwriter import Workbook


def supply_excel(header, day, lines):
    output = BytesIO()
    with Workbook(
        output, {"in_memory": True, "strings_to_urls": False, "strings_to_formulas": False}
    ) as book:
        sheet = book.add_worksheet("ORDER")
        sheet.set_paper(9)
        sheet.fit_to_pages(1, 0)
        sheet.set_margins(0.25, 0.25, 0.4, 0.4)
        sheet.center_horizontally()
        sheet.repeat_rows(0, 3)
        sheet.freeze_panes(4, 0)
        for column, width in enumerate((59, 37, 21)):
            sheet.set_column(column, column, width)

        def fmt(size=14, **kwargs):
            return book.add_format(
                {
                    "font_name": "Arial",
                    "font_size": size,
                    "align": "center",
                    "valign": "vcenter",
                    **kwargs,
                }
            )

        bold = fmt(20, bold=True, shrink=True)
        label = fmt(20, font_name="Malgun Gothic", bold=True, font_color="#FF00E6", shrink=True)
        brand = fmt(20, bold=True, font_color="#4D88DF", shrink=True)
        date_style = fmt(20, bold=True, num_format="yyyy-m-d")
        title = fmt(21, bold=True, bg_color="#FFFF00", border=1)
        name = fmt(align="left", border=1, shrink=True)
        part = fmt(border=1, num_format="@", shrink=True)
        quantity = fmt(border=1, num_format="0")
        for r, height in enumerate([30, 30, 22, 40]):
            sheet.set_row(r, height)
        sheet.write_string(0, 0, "주문: " + header["buyer"], bold)
        sheet.write_string(1, 0, "H.P. " + header["phone"], bold)
        sheet.write_string(0, 1, "증표번호:", label)
        sheet.write_datetime(1, 1, day, date_style)
        sheet.write_string(0, 2, header["brand"], brand)
        sheet.write_string(1, 2, header["vendor"], fmt(shrink=True))
        sheet.write_row(3, 0, ["PART NAME", "PART #", "QTY"], title)

        grouped = {}
        for line in lines:
            key = (line["part"], line["kind"])
            row = grouped.setdefault(key, [line["name"], line["part"], 0])
            row[2] += line["asked"]
        for index, row in enumerate(grouped.values(), 4):
            sheet.set_row(index, 23)
            sheet.write_string(index, 0, row[0], name)
            sheet.write_string(index, 1, row[1], part)
            sheet.write_number(index, 2, row[2], quantity)
        for index in range(len(grouped) + 4, 14):
            sheet.set_row(index, 23)
            for column, style in enumerate([name, part, quantity]):
                sheet.write_blank(index, column, None, style)
        sheet.print_area(0, 0, max(13, len(grouped) + 3), 2)
    return output.getvalue()
