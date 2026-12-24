"""Tracking polls use the private bridge. No booking or carrier connection."""

import unittest
from datetime import UTC, datetime
from unittest.mock import patch

import httpx

from app.fedex.delivery import _event, fetch_fedex
from app.services.delivery_types import DeliveryEvent, DeliveryScan

TRACK = "123456789012"
NEXT = "123456789013"


class TestFedexDelivery(unittest.TestCase):
    def test_codes(self):
        for code, expected in {
            "OC": "created", "PU": "accepted", "DP": "in_transit", "CP": "customs",
            "CC": "in_transit", "CD": "exception", "HP": "pickup", "OD": "out_for_delivery",
            "DE": "exception", "CA": "cancelled", "DL": "delivered", "RS": "exception",
        }.items():
            with self.subTest(code=code):
                self.assertEqual(_event({"code": code, "derived": "IT"}), DeliveryEvent(expected))
        self.assertEqual(_event({"code": "ZZ", "derived": "IT"}), DeliveryEvent("in_transit"))
        self.assertEqual(_event({"code": "ZZ"}), DeliveryEvent("unknown"))
        self.assertIsNone(_event({"scans": []}))
        self.assertIsNone(_event({"scans": [["PU", "2026-03-01T14:00:00"]]}))

    def test_event_time_and_returns(self):
        scans = [
            ["DL", "2026-03-01T10:00:00+09:00"], ["DL", "2026-03-01T08:30:00+05:00"],
            ["DL", "2026-03-01T14:00:00"], ["DL", "unexpected"], ["RS", "2026-02-28T01:00Z"],
        ]
        event = DeliveryEvent("returned", datetime(2026, 3, 1, 3, 30, tzinfo=UTC))
        self.assertEqual(_event({"code": "DL", "scans": scans}), event)
        self.assertEqual(_event({"code": "DL", "scans": scans}).scans, (
            DeliveryScan("exception", datetime(2026, 2, 28, 1, tzinfo=UTC)),
            DeliveryScan("returned", datetime(2026, 3, 1, 1, tzinfo=UTC)),
        ))
        self.assertEqual(_event({"scans": scans}), event)
        self.assertEqual(_event({"code": "DE", "scans": scans}), DeliveryEvent("exception"))

    def test_history_orders_scans_by_instant_and_keeps_the_first_scan_of_each_run(self):
        scans = [
            ["IT", "2026-03-01T10:00:00+02:00"], ["CC", "2026-03-01T07:00Z"],
            ["CP", "2026-03-01T10:00:00+04:00"], ["AR", "2026-03-01T05:30Z"],
            ["IT", "2026-03-01T05:00Z"], ["PU", "2026-03-01T13:00:00+09:00"],
            ["ZZ", "2026-03-01T05:10Z"], ["OC", "2026-03-01T01:00"],
            ["DL", "bad date"], ["DE"], None,
        ]
        result = _event({"code": "IT", "scans": scans})
        self.assertEqual(result, DeliveryEvent("in_transit", datetime(2026, 3, 1, 8, tzinfo=UTC)))
        self.assertEqual(result.scans, (
            DeliveryScan("accepted", datetime(2026, 3, 1, 4, tzinfo=UTC)),
            DeliveryScan("in_transit", datetime(2026, 3, 1, 5, tzinfo=UTC)),
            DeliveryScan("customs", datetime(2026, 3, 1, 6, tzinfo=UTC)),
            DeliveryScan("in_transit", datetime(2026, 3, 1, 7, tzinfo=UTC)),
        ))
        self.assertEqual(_event({"code": "OD", "scans": scans}).scans, result.scans)

    @patch("app.fedex.delivery.httpx.post")
    def test_batch_is_keyed_by_number(self, post):
        post.return_value.json.return_value = {
            NEXT: None, "999999999999": {"code": "DL"}, TRACK: {"code": "OC"},
        }
        numbers = [TRACK, NEXT, "123456789014"]
        self.assertEqual(fetch_fedex([*numbers, TRACK]), {TRACK: DeliveryEvent("created"), NEXT: None})
        post.assert_called_once()
        self.assertEqual(post.call_args.args[0], "http://shop-provider:8080/fedex-track")
        self.assertEqual(post.call_args.kwargs["json"], {"tracking": numbers})
        post.return_value.json.return_value = {TRACK: {"scans": [1]}, NEXT: {"code": "OD"}}
        self.assertEqual(fetch_fedex(numbers), {NEXT: DeliveryEvent("out_for_delivery")})
        post.side_effect = httpx.ReadTimeout("timeout")
        with self.assertRaises(httpx.HTTPError):
            fetch_fedex(numbers)

    @patch("app.fedex.delivery.httpx.post")
    def test_validate_before_network(self, post):
        self.assertEqual(fetch_fedex([]), {})
        for numbers in (["bad-number"], [f"{i:012}" for i in range(31)]):
            with self.assertRaises(ValueError):
                fetch_fedex(numbers)
        post.assert_not_called()
