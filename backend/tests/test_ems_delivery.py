"""Synthetic Korea Post tracking result pages. No network or registration."""

import unittest
from datetime import UTC, datetime
from unittest.mock import patch

from app.ems.delivery import _parse_ems, fetch_ems
from app.services.delivery_types import DeliveryEvent, DeliveryScan

STANDARD = "EG000000001KR"
PREMIUM = "UP000000001KR"


def page(number: str, *events: tuple[str, str]) -> str:
    rows = "".join(
        f"<tr><td>{stamp}</td><td><span>{label}</span></td><td>Office</td><td>Notes</td></tr>"
        for stamp, label in events
    )
    notice = "" if events else '<tr><td colspan="6">배달정보를 찾지 못했습니다.</td></tr>'
    return f"""
        <table><tr><th>EMS(등기)번호</th><th>보내는분/접수일자</th><th>받는분</th>
        <th>수령인/배달일자</th><th>배달결과</th><th>서비스 종류</th></tr>
        <tr><th>{number}</th><td></td><td></td><td></td><td></td><td>EMS</td></tr>
        {notice}</table>
        <table><tr><th>처리일시</th><th>처리현황</th>
        <th>우체국(PostOffice)</th><th>상세설명</th></tr>{rows}</table>"""


class TestEmsDelivery(unittest.TestCase):
    def test_scans_use_postal_sequence_and_not_notes(self):
        scans = (
            ("2026.01.01 08:02", "접수"),
            ("2026.01.02 15:43", "항공기 출발(예정,한국시간)"),
            ("2026.01.02 14:02", "상대국 도착"),
        )
        self.assertEqual(
            _parse_ems(page(STANDARD, scans[0]), STANDARD),
            DeliveryEvent("accepted", datetime(2025, 12, 31, 23, 2, tzinfo=UTC)),
        )
        html = page(STANDARD, *scans).replace("Notes", "배달완료")
        event = _parse_ems(html, STANDARD)
        self.assertEqual(event, DeliveryEvent("in_transit"))
        self.assertEqual(event.scans, (
            DeliveryScan("accepted", datetime(2025, 12, 31, 23, 2, tzinfo=UTC)),
            DeliveryScan("in_transit", datetime(2026, 1, 2, 6, 43, tzinfo=UTC)),
        ))

    def test_premium_history_skips_invalid_rows_and_keeps_repeated_transitions(self):
        html = page(
            PREMIUM,
            ("2026.01.01 08:02", "접수"),
            ("bad date", "배달완료"),
            ("2026.01.01 08:03", "배달완료"),
            ("2026.01.02 15:43", "발송"),
            ("2026.01.02 12:00", "새로운 상태"),
            ("2026.01.02 12:01", "상대국 도착"),
            ("2026.01.02 13:15", "통관 검사 대기"),
            ("2026.01.02 14:02", "통관완료"),
            ("2026.01.03 09:11", "배달완료"),
        ).replace("<td>2026.01.01 08:03", "<td>extra</td><td>2026.01.01 08:03")
        event = _parse_ems(html, PREMIUM)
        self.assertEqual(event, DeliveryEvent("delivered"))
        self.assertEqual(event.scans, (
            DeliveryScan("accepted", datetime(2025, 12, 31, 23, 2, tzinfo=UTC)),
            DeliveryScan("in_transit", None),
            DeliveryScan("customs", None),
            DeliveryScan("in_transit", None),
            DeliveryScan("delivered", None),
        ))

    def test_last_status(self):
        for label, status in {
            "접수 취소": "cancelled", "발송교환국에 도착": "in_transit", "포워더인계": "in_transit",
            "상대국 발송": "in_transit", "통관 검사 대기": "customs", "통관완료": "in_transit",
            "배달 준비": "out_for_delivery", "미배달": "exception", "교부대기": "pickup",
            "반송준비": "exception", "반송배달완료": "returned", "배달완료": "delivered",
            "새로운 상태": "unknown",
        }.items():
            with self.subTest(label=label):
                result = _parse_ems(page(PREMIUM, ("2026.01.02 09:11", label)), PREMIUM)
                self.assertEqual(result, DeliveryEvent(status))

    def test_only_explicit_no_data_with_matching_number_returns_none(self):
        self.assertIsNone(_parse_ems(page(STANDARD), STANDARD))
        for html in (
            "unavailable", page(PREMIUM), page(PREMIUM, ("2026.01.02 09:11", "배달완료")),
            page(STANDARD).replace("배달정보를 찾지 못했습니다.", ""),
            page(STANDARD, ("invalid date", "배달완료")),
        ):
            with self.assertRaises(ValueError):
                _parse_ems(html, STANDARD)

    @patch("app.ems.delivery.HTTPSConnection")
    def test_requests(self, connect):
        for track in ("MG000000001KR", "PW000000001KR", STANDARD + "&extra=1"):
            with self.assertRaises(ValueError):
                fetch_ems(track)
        connect.assert_not_called()
        conn = connect.return_value
        response = conn.getresponse.return_value
        response.status = 200
        response.read.return_value = page(PREMIUM, ("2026.01.02 09:11", "상대국 발송")).encode()
        self.assertEqual(fetch_ems(PREMIUM), DeliveryEvent("in_transit"))
        connect.assert_called_once_with("service.epost.go.kr", timeout=8)
        conn.request.assert_called_once_with(
            "GET", f"/trace.RetrieveEmsRigiTraceList.comm?POST_CODE={PREMIUM}&displayHeader=N",
        )
        conn.close.assert_called_once()
        response.status = 503
        with self.assertRaises(ValueError):
            fetch_ems(STANDARD)
        conn.getresponse.side_effect = TimeoutError
        with self.assertRaises(ValueError):
            fetch_ems(STANDARD)
