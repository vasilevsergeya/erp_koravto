"""Read Korea Post's international tracking results. Never submit an application."""

from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from http.client import HTTPException, HTTPSConnection
from urllib.parse import urlencode

from app.ems.koreapost import valid_track
from app.services.delivery_types import DeliveryEvent, DeliveryScan, status_changes

_PATH = "/trace.RetrieveEmsRigiTraceList.comm"
_LIMIT = 512_000
_KST = timezone(timedelta(hours=9))


class _TrackingPage(HTMLParser):
    """Keep table cells only. Links, scripts and delivery notes are not statuses."""

    def __init__(self):
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self.table: list[list[str]] = []
        self.row: list[str] = []
        self.cell: list[str] | None = None
        self.skip = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip = True
        elif tag == "table":
            self.table = []
        elif tag == "tr":
            self.row = []
        elif tag in ("td", "th"):
            self.cell = []

    def handle_data(self, data):
        if not self.skip and self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = False
        elif tag in ("td", "th") and self.cell is not None:
            self.row.append("".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.row:
            self.table.append(self.row)
            self.row = []
        elif tag == "table" and self.table:
            self.tables.append(self.table)
            self.table = []


def _status(label: str) -> str:
    # Match final events exactly. In particular 미배달 and 반송준비 are not final.
    if label in ("배달완료", "배달성공", "배송완료"):
        return "delivered"
    if label in ("반송완료", "반송배달", "반송배달완료"):
        return "returned"
    if label in ("접수취소", "발송취소", "예약취소"):
        return "cancelled"
    if label.startswith(("미배달", "배달불가", "반송", "배달실패", "통관불가", "수취거절")):
        return "exception"
    if label in ("접수", "접수완료", "집하완료"):
        return "accepted"
    if label in ("접수신청", "사전접수", "운송장출력", "수거준비", "예약접수"):
        return "created"
    if label.startswith(("배달준비", "배달출발", "배달중", "배송출발")):
        return "out_for_delivery"
    if label.startswith(("교부대기", "창구교부대기", "수령대기")):
        return "pickup"
    if label.startswith(("통관완료", "통관검사완료", "세관반출", "통관및분류완료")):
        return "in_transit"
    if "통관" in label or "세관" in label:
        return "customs"
    if label.startswith((
        "발송", "도착", "운송", "상대국", "항공", "교환국", "발착", "인계",
        "중계국", "경유국", "배달국도착", "국내도착", "포워더인계",
    )):
        return "in_transit"
    return "unknown"


def _scan(row: list[str]) -> DeliveryScan:
    stamp, label, _, _ = row
    timestamp = datetime.strptime(stamp, "%Y.%m.%d%H:%M")
    status = _status(label)
    # ePOST gives no offset for destination events.
    korea = status in ("created", "accepted") or "한국시간" in label
    return DeliveryScan(status, timestamp.replace(tzinfo=_KST) if korea else None)


def _parse_ems(html: str, tracking: str) -> DeliveryEvent | None:
    page = _TrackingPage()
    page.feed(html)
    page.close()
    headers = [table for table in page.tables if table[0][0] == "EMS(등기)번호"]
    scans = [table for table in page.tables if table[0][:2] == ["처리일시", "처리현황"]]
    if len(headers) != 1 or len(scans) != 1:
        raise ValueError("Unexpected EMS tracking result")
    summary = headers[0][1:]
    if not summary or summary[0][0] != tracking:
        raise ValueError("Mismatched EMS number")
    events = scans[0][1:]
    # Unscanned shipments include a separate one-cell notice below the number.
    if (
        not events and len(summary) == 2 and len(summary[1]) == 1
        and "배달정보를찾지못했습니다" in summary[1][0]
    ):
        return None
    if len(summary) != 1 or not events or len(events[-1]) != 4:
        raise ValueError("Missing EMS scan")
    # Local time at the receiving post can be earlier than the previous Korean
    # scan. Use the carrier's sequence, not a comparison of naive timestamps.
    latest = _scan(events[-1])
    history = []
    for row in events[:-1]:
        try:
            history.append(_scan(row))
        except ValueError:
            # A malformed older row does not invalidate the current status.
            continue
    history.append(latest)
    return DeliveryEvent(latest.status, latest.event_at, status_changes(history))


def fetch_ems(tracking: str) -> DeliveryEvent | None:
    if not any(valid_track(service, tracking, production=True) for service in ("31", "32")):
        raise ValueError("Invalid production EMS number")
    # Keep the query string (including the tracking number) out of httpx logs.
    conn = HTTPSConnection("service.epost.go.kr", timeout=8)
    try:
        query = urlencode({"POST_CODE": tracking, "displayHeader": "N"})
        conn.request("GET", _PATH + "?" + query)
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("EMS tracking unavailable")
        raw = response.read(_LIMIT + 1)
        if len(raw) > _LIMIT:
            raise ValueError("Oversized EMS result")
    except (OSError, HTTPException):
        raise ValueError("EMS tracking unavailable") from None
    finally:
        conn.close()
    return _parse_ems(raw.decode("utf-8"), tracking)
