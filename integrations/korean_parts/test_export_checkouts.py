import json
import sqlite3
import unittest

from export_checkouts import export_row


class PricingTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE audit_shipping_quotes(cart_id, quote_id, created_at, snapshot_json);
            CREATE TABLE audit_cart_events(id, cart_id, action, created_at, items_json);
        """)
        self.cart = {
            "id": 10, "created_at": 1, "updated_at": 4, "customer_json": "{}",
            "quote_id": "current", "shipping_json": '{"amount":"6.75","currency":"USD"}',
            "items_json": '[{"product_id":23,"quantity":3,"price":"2.55"}]',
            "currency": "USD", "order_id": None, "total": "7.65",
        }
        self.db.execute("INSERT INTO audit_shipping_quotes VALUES (10,'current',3,?)",
                        (self.cart["shipping_json"],))
        self.db.execute("INSERT INTO audit_cart_events VALUES (1,10,'shipping_success',3,?)",
                        (self.cart["items_json"],))

    def test_quote_and_subtotal_are_separate(self):
        row = export_row(self.db, self.cart, 5000)
        self.assertEqual(row["shipping_amount"], "6.75")
        self.assertEqual(row["total"], "7.65")
        for changed in (
            {"quote_id": "new"}, {"currency": "KRW"}, {"shipping_json": None},
            {"shipping_json": '{"errors":["no_rates"]}'},
        ):
            self.assertIsNone(export_row(self.db, {**self.cart, **changed}, 5000)["shipping_amount"])

    def test_quantity_change_invalidates_shipping_and_old_subtotal(self):
        items = json.loads(self.cart["items_json"])
        items[0]["quantity"] = 2
        self.cart["items_json"] = json.dumps(items)
        row = export_row(self.db, self.cart, 5000)
        self.assertIsNone(row["shipping_amount"])
        self.assertEqual(row["total"], "5.10")
