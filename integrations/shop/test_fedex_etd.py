"""Offline tests. Never call FedEx or use an actual provider profile."""

import json
import sys
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests

import bridge
import fedex_etd


class TestInvoiceImages(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(account_number="example", client_id="project", pickup_type="USE_SCHEDULED_PICKUP")
        self.profile = dict(account_number="example", client_id="project", company="Example",
                            registration="example-reg", signature="IMAGE_3", letterhead="IMAGE_2")
        self.file = self.enterContext(patch.object(fedex_etd, "_PROFILE"))
        self.file.read_text.return_value = json.dumps(self.profile)
        self.invoice = {"documentFormat": {"docType": "PDF", "stockType": "PAPER_LETTER"}}
        self.shipment = {
            "shipper": {"address": {"countryCode": "KR"}, "contact": {"companyName": "Example"},
                        "tins": [{"number": "example-reg", "tinType": "BUSINESS_NATIONAL"}]},
            "recipients": [{"address": {"countryCode": "ID"}}],
            "shipmentSpecialServices": {
                "specialServiceTypes": ["ELECTRONIC_TRADE_DOCUMENTS"],
                "etdDetail": {"requestedDocumentTypes": ["COMMERCIAL_INVOICE"]},
            },
            "shippingDocumentSpecification": {
                "shippingDocumentTypes": ["COMMERCIAL_INVOICE"],
                "commercialInvoiceDetail": self.invoice,
            },
        }
        self.enterContext(patch.object(bridge, "settings", return_value={"shipping": self.cfg}))
        shipping = SimpleNamespace(_base_url=lambda cfg: "https://apis.fedex.com",
                                   _token=Mock(return_value="test"))
        self.enterContext(patch.dict(sys.modules, {"shipping": shipping}))
        self.post = self.enterContext(patch.object(requests, "post"))
        self.post.return_value.status_code = 200
        self.post.return_value.json.return_value = {"output": {}}

    def send(self):
        return bridge.fedex_ship({"reference": "TEST", "shipment": self.shipment})

    def test_etd_only_changes_invoice_and_preserves_format(self):
        expected = deepcopy(self.shipment)
        expected["pickupType"] = self.cfg["pickup_type"]
        details = expected["shippingDocumentSpecification"]["commercialInvoiceDetail"]
        details["customerImageUsages"] = [
            {"id": "IMAGE_3", "type": "SIGNATURE"}, {"id": "IMAGE_2", "type": "LETTER_HEAD"}
        ]
        self.assertEqual(self.send(), {"output": {}})
        self.post.assert_called_once()
        self.assertEqual(self.post.call_args.kwargs["json"]["requestedShipment"], expected)

    def test_manual_and_non_etd_unchanged(self):
        del self.shipment["shipmentSpecialServices"]
        for key in ("non_etd", "manual"):
            if key == "manual":
                del self.shipment["shippingDocumentSpecification"]
            original = deepcopy(self.shipment)
            fedex_etd.apply_invoice_images(self.shipment, self.cfg)
            self.assertEqual(self.shipment, original)
        self.file.read_text.assert_not_called()

    def test_other_documents_or_origin(self):
        for change in (
            {"shipper": {"address": {"countryCode": "US"}}},
            {"shipmentSpecialServices": {"specialServiceTypes": ["ELECTRONIC_TRADE_DOCUMENTS"],
                                         "etdDetail": {"requestedDocumentTypes": ["PRO_FORMA_INVOICE"]}}},
        ):
            fedex_etd.apply_invoice_images({**self.shipment, **change}, self.cfg)
        self.file.read_text.assert_not_called()

    def test_import_rules(self):
        for country in "BV CC CV CX EH FK GS HM IO NF PN SJ TF UM GR DZ ZZ".split():
            with self.subTest(country=country):
                self.shipment["recipients"][0]["address"]["countryCode"] = country
                fedex_etd.apply_invoice_images(self.shipment, self.cfg)
                self.assertNotIn("customerImageUsages", self.invoice)
        self.file.read_text.assert_not_called()
        self.shipment["recipients"][0]["address"]["countryCode"] = "BJ"
        fedex_etd.apply_invoice_images(self.shipment, self.cfg)
        self.assertEqual(self.invoice["customerImageUsages"], [{"id": "IMAGE_3", "type": "SIGNATURE"}])

    def test_unconfigured(self):
        self.file.read_text.side_effect = FileNotFoundError
        self.assertEqual(self.send(), {"output": {}})
        self.assertNotIn("customerImageUsages", self.invoice)

    def test_wrong_profile_or_invalid_indexes_block_before_transport(self):
        for change in ({"company": "Other"}, {"registration": "other-reg"},
                       {"account_number": "other"}, {"client_id": "other"},
                       {"letterhead": "IMAGE_3"}, {"signature": "IMAGE_0"},
                       {"signature": None}, {"letterhead": "IMAGE_6"}):
            with self.subTest(change=change):
                self.file.read_text.return_value = json.dumps({**self.profile, **change})
                self.assertEqual(self.send(), {"rejected": "ETD.IMAGE.CONFIGURATION"})
        self.file.read_text.return_value = "malformed"
        self.assertEqual(self.send(), {"rejected": "ETD.IMAGE.CONFIGURATION"})
        self.file.read_text.side_effect = PermissionError
        self.assertEqual(self.send(), {"rejected": "ETD.IMAGE.CONFIGURATION"})
        self.post.assert_not_called()

    def test_cannot_inject_image_ids(self):
        self.invoice["customerImageUsages"] = [{"id": "IMAGE_3", "type": "SIGNATURE"}]
        self.assertEqual(self.send(), {"rejected": "ETD.IMAGE.CONFIGURATION"})
        self.post.assert_not_called()

    def test_image_error_does_not_retry_or_downgrade(self):
        code = "SHIPMENT.ELECTRONICIMAGE.REQUIRED"
        self.post.return_value.status_code = 400
        self.post.return_value.json.return_value = {"errors": [{"code": code}]}
        self.assertEqual(self.send(), {"rejected": code})
        self.post.assert_called_once()
