"""Run inside the provider environment. No network access required."""
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import requests

import bridge


class TestShipmentTransport(unittest.TestCase):
    def call(self, status, result):
        cfg = {"shipping": {"account_number": "example", "pickup_type": "USE_SCHEDULED_PICKUP"}}
        shipping = SimpleNamespace(_base_url=lambda c: "https://apis.fedex.com", _token=lambda c: "mock")
        with (
            patch.dict(sys.modules, {"shipping": shipping}),
            patch.object(bridge, "settings", return_value=cfg),
            patch.object(requests, "post") as post,
        ):
            post.return_value.status_code = status
            post.return_value.json.return_value = result
            if status is None:
                post.side_effect = requests.Timeout
            response = bridge.fedex_ship({"reference": "TEST", "shipment": {}})
            post.assert_called_once()
            self.assertEqual(post.call_args.args[0], "https://apis.fedex.com/ship/v1/shipments")
            args = post.call_args.kwargs
            self.assertFalse(args["allow_redirects"])
            self.assertEqual(args["json"]["accountNumber"], {"value": "example"})
            self.assertEqual(args["json"]["requestedShipment"]["pickupType"], "USE_SCHEDULED_PICKUP")
            self.assertEqual(args["json"]["labelResponseOptions"], "LABEL")
            self.assertEqual(args["json"]["processingOptionType"], "SYNCHRONOUS_ONLY")
            self.assertEqual(args["headers"]["x-customer-transaction-id"], "TEST")
            return response

    def test_create(self):
        self.assertEqual(self.call(200, {"output": {}}), {"output": {}})

    def test_timeout_and_server_failure(self):
        for status in (None, 503, 502, 429, 302):
            self.assertEqual(self.call(status, {}), {"uncertain": True})

    def test_rejection(self):
        self.assertEqual(self.call(400, {"errors": [{"code": "TEST.CODE"}]}), {"rejected": "TEST.CODE"})
        self.assertEqual(self.call(422, {"errors": [{"code": "unsafe text"}]}), {"rejected": "HTTP_422"})


if __name__ == "__main__":
    unittest.main()
