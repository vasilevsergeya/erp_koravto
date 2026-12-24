"""Run unittest inside the provider image with its read-only carrier libraries."""
import unittest
from decimal import Decimal
from unittest.mock import patch

import order_rates as rates

PARCEL = dict(country="US", city="Test", region="NY", postal="10001", kg="1.25",
              cm=["20", "15", "10"], quantity=2, value="20.00", currency="USD")
CFG = {"shipping": {}, "partner": {"currency": "USD", "exchange_rate": "0.001"}}


def sheet(code="01", country="US"):
    return f"""<script>var emsgubun = "{code}"; maxwgt = '20000';</script>
    <select name="nation"><option value="{country}" selected></option></select>
    <select name="paper"><option value="N" selected></option></select>
    <table><tr><td>Length&lt;=1.5m , Length+Girth&lt;=2.75m</td></tr>
    <tr><th>Expected delivery days</th><td>0 - 4 days <span>Notice</span></td></tr>
    <tr><th>Postage</th><td>24,000 won</td></tr>
    <tr><th>Total Price</th><td>28,500 won (rate apply area)</td></tr></table>""".replace(
        "&lt;", "<").encode()


class OrderRates(unittest.TestCase):
    def test_fedex_duration_without_date(self):
        payload = {"output": {"rateReplyDetails": [
            {"serviceType": "A", "operationalDetail": {"transitTime": "THREE_DAYS"}},
            {"serviceType": "B", "commit": {"transitDays": {"value": "ONE_DAY"}}},
            {"serviceType": "C", "operationalDetail": {"transitTime": "UNKNOWN"}},
        ]}}
        self.assertEqual(rates.transit_days(payload), {"A": 3, "B": 1})

    def test_rounding(self):
        for kg, standard, premium in [
            ("0.1", "0.5", "0.5"), ("0.51", "0.75", "1"), ("1.24", "1.25", "1.5"),
            ("1.751", "2", "2"), ("20.15", "20.5", "21"),
        ]:
            self.assertEqual(rates.chargeable(Decimal(kg), False), Decimal(standard))
            self.assertEqual(rates.chargeable(Decimal(kg), True), Decimal(premium))

    @patch.object(rates, "post_form")
    def test_total_with_surcharge_and_volume(self, post):
        post.side_effect = [b"<xsync/>", sheet()]
        row = rates.ems(dict(PARCEL, cm=["30", "30", "25"]), False)[0]
        self.assertEqual(row["amount"], "28500")
        self.assertEqual(row["service"], "31")
        self.assertEqual((row["days_min"], row["days_max"]), (0, 4))
        payload = post.call_args.args[1]
        self.assertEqual(payload["weight"], "4000")
        self.assertEqual(payload["paper"], "N")
        self.assertFalse({"city", "region", "postal"} & payload.keys())

    @patch.object(rates, "post_form")
    def test_limits_and_suspension(self, post):
        post.side_effect = [b"<xsync/>", sheet(), b"<xsync/>", sheet(),
            b"<xsync><xsyncData><arrivnationcd>US</arrivnationcd><stopyn>Y</stopyn></xsyncData></xsync>"]
        self.assertIn("error", rates.ems(dict(PARCEL, kg="21"), False)[0])
        self.assertIn("error", rates.ems(dict(PARCEL, cm=["1", "151", "1"]), False)[0])
        self.assertIn("приостановлен", rates.ems(PARCEL, True)[0]["error"])
        self.assertEqual(post.call_count, 5)

    @patch.object(rates, "post_form")
    def test_one_unavailable_service_preserves_other_rates(self, post):
        def form(method, data):
            if "emsgb" in data:
                return b"<xsync/>"
            if data["emsgubun"] == "01":
                raise TimeoutError
            return sheet("02")

        post.side_effect = form
        a, b, c = rates.estimate(dict(PARCEL, city="", postal="", region=""), CFG)
        self.assertIn("индекс", a["error"])
        self.assertIn("город", a["error"])
        self.assertIn("error", b)
        self.assertEqual(c["usd"], "28.50")
        self.assertEqual(c["service"], "32")

    @patch("shipping._token", return_value="test")
    @patch.object(rates.requests, "post")
    def test_all_fedex_account_rates_one_package_no_booking(self, post, token):
        cfg = {"origin_json": '{"country_code":"KR","city":"Test","address1":"Test","postal_code":"04524"}',
               "environment": "test", "account_number": "test", "pickup_type": "TEST"}
        post.return_value.status_code = 200
        post.return_value.json.return_value = {"output": {"rateReplyDetails": [
            {"serviceType": name, "serviceName": "Special rate", "ratedShipmentDetails": [
                {"rateType": "ACCOUNT", "totalNetCharge": 45000, "currency": "KRW"},
                {"rateType": "PREFERRED_CURRENCY", "totalNetCharge": 40, "currency": "USD"},
            ], "commit": {"dateDetail": {"dayFormat": "2026-03-05"}}}
            for name in ["INTERNATIONAL_ECONOMY", "FEDEX_INTERNATIONAL_PRIORITY"]
        ]}}
        rows = rates.fedex(PARCEL, cfg, CFG["partner"])
        self.assertEqual(len(rows), 2)
        self.assertEqual({row["service"] for row in rows},
                         {"INTERNATIONAL_ECONOMY", "FEDEX_INTERNATIONAL_PRIORITY"})
        self.assertEqual(rows[0]["delivery_date"], "2026-03-05")
        self.assertEqual(Decimal(rows[0]["usd"]), 40)
        self.assertEqual(Decimal(rows[0]["amount"]), 45000)
        post.assert_called_once()
        self.assertTrue(post.call_args.args[0].endswith("/rate/v1/rates/quotes"))
        body = post.call_args.kwargs["json"]
        self.assertTrue(body["rateRequestControlParameters"]["returnTransitTimes"])
        shipment = body["requestedShipment"]
        self.assertNotIn("serviceType", shipment)
        self.assertNotIn("streetLines", shipment["shipper"]["address"])
        self.assertEqual(shipment["totalPackageCount"], 1)
        self.assertEqual(shipment["requestedPackageLineItems"][0]["weight"]["value"], 1.25)
        self.assertEqual(shipment["customsClearanceDetail"]["commodities"][0]["quantity"], 2)
        self.assertEqual(shipment["customsClearanceDetail"]["commodities"][0]["customsValue"],
                         {"amount": 20.0, "currency": "USD"})

        # A freight-only rate request must still reach the quote endpoint.
        post.reset_mock()
        self.assertEqual(rates.fedex(dict(PARCEL, currency=""), cfg, CFG["partner"]), rows)
        post.assert_called_once()
        self.assertTrue(post.call_args.args[0].endswith("/rate/v1/rates/quotes"))
        quick = post.call_args.kwargs["json"]["requestedShipment"]
        self.assertNotIn("customsClearanceDetail", quick)
        self.assertEqual(quick["requestedPackageLineItems"], shipment["requestedPackageLineItems"])
        self.assertEqual(shipment["packagingType"], "YOUR_PACKAGING")
        self.assertEqual(shipment["requestedPackageLineItems"][0]["dimensions"],
                         dict(length=20, width=15, height=10, units="CM"))

        for code in (
            "FEDEX_BOX", "FEDEX_PAK", "FEDEX_TUBE", "FEDEX_ENVELOPE", "FEDEX_SMALL_BOX",
            "FEDEX_MEDIUM_BOX", "FEDEX_LARGE_BOX", "FEDEX_EXTRA_LARGE_BOX",
            "FEDEX_10KG_BOX", "FEDEX_25KG_BOX",
        ):
            post.reset_mock()
            parcel = dict(PARCEL, fedex_package_type=code)
            del parcel["cm"]
            with patch.object(rates, "ems") as ems:
                options = rates.estimate(parcel, dict(CFG, shipping=cfg))
                ems.assert_not_called()
            self.assertEqual(options[:2], rows)
            self.assertEqual([o["name"] for o in options[2:] if o["error"]], ["EMS", "EMS Premium"])
            post.assert_called_once()
            standard = post.call_args.kwargs["json"]["requestedShipment"]
            self.assertEqual(standard["packagingType"], code)
            package, = standard["requestedPackageLineItems"]
            self.assertNotIn("dimensions", package)
            self.assertEqual(package["weight"], {"units": "KG", "value": 1.25})

            # The 1C dimensions in the shared quote must reach both EMS jobs only.
            post.reset_mock()
            measured = dict(PARCEL, fedex_package_type=code)
            with patch.object(rates, "ems", return_value=[]) as ems:
                options = rates.estimate(measured, dict(CFG, shipping=cfg))
                self.assertEqual(ems.call_count, 2)
                ems.assert_any_call(measured, False)
                ems.assert_any_call(measured, True)
            self.assertEqual(options, rows)
            post.assert_called_once()
            fedex = post.call_args.kwargs["json"]["requestedShipment"]
            self.assertEqual(fedex["packagingType"], code)
            self.assertEqual(fedex["requestedPackageLineItems"], [package])

        post.reset_mock()
        unknown = dict(PARCEL, fedex_package_type="UNSUPPORTED")
        self.assertIn("тип упаковки", rates.fedex(unknown, cfg, CFG["partner"])[0]["error"])
        post.assert_not_called()
