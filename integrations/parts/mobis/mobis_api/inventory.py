"""Parse the public Mobis dealer-inventory HTML; never turn an error into zero."""
import re
from dataclasses import asdict, dataclass

from bs4 import BeautifulSoup


class UpstreamError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class Inventory:
    value: int | str
    pages: int
    rows_on_first_page: int
    lower_bound: int
    exact: bool

    def to_dict(self):
        return asdict(self)


def normalize_part_number(value: str) -> str:
    if len(value) > 64 or not re.fullmatch(r"[A-Za-z0-9\s-]+", value, flags=re.ASCII):
        raise ValueError("Use 5–30 Latin letters/digits; spaces and hyphens are allowed.")
    result = re.sub(r"[\s-]", "", value).upper()
    if not 5 <= len(result) <= 30:
        raise ValueError("Part number must contain 5–30 Latin letters/digits.")
    return result


def parse_inventory(html: str) -> Inventory:
    soup = BeautifulSoup(html, "html.parser")
    flags = {
        "maintenance": "maintenance",
        "rateLimited": "rate_limited",
        "sessionExpired": "session_expired",
        "black": "access_blocked",
    }
    # Mobis sends these flags together with a misleading .nodata element.
    for flag, code in flags.items():
        node = soup.find("input", id=flag) or soup.find("input", attrs={"name": flag})
        if node and str(node.get("value", "")).strip().upper() == "Y":
            raise UpstreamError(code)

    table = soup.select_one(".table-list.sg-table")
    if table is None:
        no_data = soup.select_one(".nodata")
        # Recognize only Mobis' actual empty-result message, never an arbitrary error page.
        if no_data and "검색된 보유점이 없습니다" in no_data.get_text(" ", strip=True):
            return Inventory(0, 0, 0, 0, True)
        raise UpstreamError("unexpected_response")

    rows = table.select("ul.table-d > li[role='row']")
    count = len(rows)
    if not 1 <= count <= 10:
        raise UpstreamError("unexpected_response")
    if any(len(row.select(".t-td[role='cell']")) < 5 for row in rows):
        raise UpstreamError("incomplete_response")

    pagination = table.select_one("ul.indicator")
    observed_pages = {1}
    if pagination:
        for link in pagination.select("a"):
            label = link.get_text(strip=True)
            if label.isdigit():
                observed_pages.add(int(label))
            for attr in ("href", "onclick"):
                observed_pages.update(int(n) for n in re.findall(
                    r"fnSInventoryPageLoad\(\s*(\d+)\s*\)", str(link.get(attr, ""))))

    # Page controls can show only the first group. The total is used exclusively
    # to recover the real number of pages, never as the returned quantity.
    total = None
    total_node = table.find_previous_sibling("div", class_="b")
    if total_node:
        match = re.fullmatch(r"총\s*([\d,]+)\s*개", total_node.get_text(" ", strip=True))
        if match:
            total = int(match.group(1).replace(",", ""))
    if total is not None:
        pages = (total + 9) // 10
        if total < count or max(observed_pages) > pages or count != min(total, 10):
            raise UpstreamError("inconsistent_response")
        if pages > 1 and (pagination is None or max(observed_pages) < 2):
            raise UpstreamError("incomplete_pagination")
    else:
        pages = max(observed_pages)
        # Without a total, a next-group arrow does not establish the last page.
        if pagination and pagination.select(".next, .last, .btn-next, .btn-last"):
            raise UpstreamError("incomplete_pagination")
    if pages > 1:
        if count != 10:
            raise UpstreamError("inconsistent_response")
        lower = (pages - 1) * 10
        return Inventory(f"{lower}+", pages, count, lower, False)
    return Inventory(count, 1, count, count, True)
