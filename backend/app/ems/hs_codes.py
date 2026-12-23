"""Korea Post's public HS directory and line-specific rejection history."""

import re
import time
from functools import lru_cache
from html.parser import HTMLParser
from threading import BoundedSemaphore

import httpx

URL = "https://ems.epost.go.kr/front.EmsSearchHscode.postal"
_slots = BoundedSemaphore(3)


class DirectoryUnavailable(Exception):
    pass


class DirectoryParser(HTMLParser):
    """Only take data from the search table, never markup or scripts."""

    def __init__(self, heading: str):
        super().__init__()
        self.heading = heading
        self.inside = self.finished = self.empty = self.has_rows = False
        self.codes: dict[str, list[str]] = {}

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "tbody" and values.get("id") == "srchResult":
            self.inside = True
        if not self.inside or tag != "td":
            return
        code = (values.get("hscdno") or "").strip()
        if not re.fullmatch(r"[0-9]{6,10}", code):
            return
        self.has_rows = True
        # The directory also returns matches in descriptions from unrelated headings.
        if not code.startswith(self.heading):
            return
        name = " ".join((values.get("econtents") or values.get("hcontents") or "").split())[:180]
        labels = self.codes.setdefault(code, [])
        if name and len(labels) < 10 and all(s.casefold() != name.casefold() for s in labels):
            labels.append(name)

    def handle_endtag(self, tag):
        if tag == "tbody" and self.inside:
            self.inside = False
            self.finished = True

    def handle_data(self, data):
        if self.inside and "검색값이 없습니다" in data:
            self.empty = True


@lru_cache(maxsize=256)
def _load(heading: str, period: int):
    # The cache key contains the four public digits and a six-hour time window.
    if not _slots.acquire(timeout=0.25):
        raise DirectoryUnavailable
    try:
        form = {"gubun": "03", "mobileYn": "N", "searchDiv": "kindSearch", "keyword": heading}
        with httpx.stream(
            "POST", URL, data=form, timeout=httpx.Timeout(5, connect=3),
            follow_redirects=False, trust_env=False,
        ) as response:
            response.raise_for_status()
            raw = bytearray()
            for chunk in response.iter_bytes():
                if len(raw) + len(chunk) > 2_000_000:
                    raise DirectoryUnavailable
                raw.extend(chunk)
        parser = DirectoryParser(heading)
        parser.feed(raw.decode("utf-8"))
        parser.close()
        if not parser.finished or not (parser.has_rows or parser.empty):
            raise DirectoryUnavailable
        return [{"code": code, "names": names} for code, names in parser.codes.items()]
    except (httpx.HTTPError, UnicodeError, ValueError) as exc:
        raise DirectoryUnavailable from exc
    finally:
        _slots.release()


def lookup(heading: str):
    if not re.fullmatch(r"[0-9]{4}", heading):
        raise ValueError("Invalid HS heading")
    return _load(heading, int(time.monotonic() // 21600))


def rejected_hs(record):
    # ERR-223 covers unrelated errors. Match only a sanitized, confirmed HS hint.
    if record.state == "rejected":
        match = re.search(r"\bERR-223\. Проверьте HS-код ([0-9]{6,10})\b", record.error or "")
        if match:
            return match[1]
    return None


def rejected_lines(saved, code):
    # Korea Post reports a code, not a row number. Match every occurrence
    # in the actual declaration, never an old parcel-wide default.
    if not code or not saved.get("itemized"):
        return []
    items = saved["parcel"]["items"]
    # A removed or manually added line must not move this warning to a
    # different 1C position, even when the same part occurs several times.
    indices = saved.get("source_indices", range(len(items)))
    return [
        {"index": index, "part": item["part"]}
        for index, item in zip(indices, items, strict=True)
        if index is not None and item.get("hs") == code
    ]
