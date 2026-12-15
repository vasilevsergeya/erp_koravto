import unittest
from decimal import Decimal
from types import SimpleNamespace

from app.api.shopify_checkouts import checkout_prices
from app.integrations.shopify_checkouts import checkout_values, shipping_amount


class PriceTests(unittest.TestCase):
    def test_delivery_is_not_inferred_from_totals(self):
        self.assertIsNone(shipping_amount({}))
        self.assertIsNone(shipping_amount({"shipping_lines": []}))
        self.assertIsNone(shipping_amount({"shipping_lines": [{"price": "7"}, {}]}))
        self.assertEqual(shipping_amount({"shipping_lines": [{"price": 0}]}), 0)

    def test_multiple_shipments_and_adjustments_keep_shopify_total(self):
        fields = checkout_values({
            "id": 1,
            "created_at": "2026-12-01T10:00:00Z",
            "updated_at": "2026-12-01T10:00:00Z",
            "line_items": [{"quantity": 3, "price": "1.10"}],
            "shipping_lines": [{"price": "2.01"}, {"price": "0.10"}],
            "total_price": "5.01",
        })
        self.assertEqual(fields["shipping_amount"], Decimal("2.11"))
        self.assertEqual(fields["total"], "5.01")
        fields["total"] = Decimal(fields["total"])
        values = checkout_prices(SimpleNamespace(**fields))
        self.assertEqual(values["items_total"], "3.30")
        self.assertEqual(values["adjustment"], "-0.40")
        self.assertEqual(values["total"], "5.01")

    def test_missing_price_does_not_become_zero(self):
        cart = SimpleNamespace(
            items=[{"quantity": 2, "price": None}, {"quantity": 1, "price": "0.00"}],
            shipping_amount=Decimal("0.00"),
            total=None,
        )
        result = checkout_prices(cart)
        self.assertIsNone(result["items_total"])
        self.assertIsNone(result["items"][0]["line_total"])
        self.assertEqual(result["items"][1]["line_total"], "0.00")
        self.assertIsNone(result["total"])
        self.assertEqual(result["shipping_amount"], "0.00")
