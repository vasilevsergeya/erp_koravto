"""Run inside the provider environment. No network access required."""

import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
from fastapi import HTTPException

import bridge

TRACK = "123456789012"
NEXT = "123456789013"


def group(number, **kwargs):
    row = {"trackingNumberInfo": {"trackingNumber": number}, **kwargs}
    return {"trackingNumber": number, "trackResults": [row]}


class TestFedexTrack(unittest.TestCase):
    def setUp(self):
        self.cfg = {
            "shipping": {"example": True},
            "fedex_tracking": {"client_id": "test", "client_secret": "mock", "environment": "production"},
        }
        self.shipping = SimpleNamespace(
            _base_url=Mock(return_value="https://apis.fedex.com"), _token=Mock(return_value="mock"),
        )
        self.enterContext(patch.dict(sys.modules, {"shipping": self.shipping}))
        self.enterContext(patch.object(bridge, "settings", return_value=self.cfg))
        self.post = self.enterContext(patch.object(requests, "post"))
        self.post.return_value.status_code = 200

    def test_request_and_reduced_response(self):
        scan = {"date": "2026-12-01T12:30:00Z", "eventType": "OD", "scanLocation": {"city": "x"}}
        groups = [
            group(NEXT, error={"code": "TRACKING.TRACKINGNUMBER.NOTFOUND"}),
            group(TRACK, latestStatusDetail={"code": "OD", "derivedCode": "IT"},
                  scanEvents=[scan], recipientInformation={"private": True}),
            group("999999999999", latestStatusDetail={"code": "DL"}),
        ]
        self.post.return_value.json.return_value = {"output": {"completeTrackResults": groups}}
        result = bridge.fedex_track({"tracking": [TRACK, NEXT]})
        self.assertEqual(result, {
            TRACK: {"code": "OD", "derived": "IT", "scans": [["OD", scan["date"]]]}, NEXT: None,
        })
        self.shipping._token.assert_called_once_with(self.cfg["fedex_tracking"])
        self.post.assert_called_once()
        self.assertEqual(self.post.call_args.args[0], "https://apis.fedex.com/track/v1/trackingnumbers")
        args = self.post.call_args.kwargs
        self.assertFalse(args["allow_redirects"])
        self.assertEqual(args["json"], {
            "trackingInfo": [{"trackingNumberInfo": {"trackingNumber": n}} for n in (TRACK, NEXT)],
            "includeDetailedScans": True,
        })

    def test_reject_ambiguous_mismatched_and_error_results(self):
        valid = group(TRACK, latestStatusDetail={"code": "DL"})
        for groups in (
            [valid, valid], [dict(valid, trackResults=valid["trackResults"] * 2)],
            [group(TRACK, trackingNumberInfo={"trackingNumber": NEXT})],
            [group(TRACK, error={"code": "UNEXPECTED"})],
        ):
            self.assertEqual(bridge._track_results(groups, [TRACK]), {})

    def test_reject_invalid_batches_and_sandbox(self):
        for numbers in ([], [TRACK, TRACK], ["bad"], [f"{n:012}" for n in range(31)]):
            with self.assertRaises(HTTPException):
                bridge.fedex_track({"tracking": numbers})
        self.shipping._base_url.return_value = "https://apis-sandbox.fedex.com"
        with self.assertRaises(HTTPException):
            bridge.fedex_track({"tracking": [TRACK]})
        self.shipping._token.assert_not_called()
        self.post.assert_not_called()

    def test_denial_and_outage_are_not_missing_tracking(self):
        for status in (401, 403, 429, 502):
            self.post.return_value.status_code = status
            with self.assertRaises(HTTPException):
                bridge.fedex_track({"tracking": [TRACK]})
        self.shipping._token.assert_called_with(self.cfg["fedex_tracking"])
        self.post.side_effect = requests.Timeout
        with self.assertRaises(HTTPException):
            bridge.fedex_track({"tracking": [TRACK]})

    def test_no_fallback_to_shipping_account(self):
        del self.cfg["fedex_tracking"]
        with self.assertRaises(HTTPException) as exception:
            bridge.fedex_track({"tracking": [TRACK]})
        self.assertEqual(exception.exception.status_code, 503)
        self.assertEqual(exception.exception.detail, "Production tracking unavailable")
        self.shipping._token.assert_not_called()
        self.post.assert_not_called()
