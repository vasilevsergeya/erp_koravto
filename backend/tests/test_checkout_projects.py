import os
import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import delete

from app.api.korean_parts_checkouts import Batch, receive, source_auth
from app.api.shopify_checkouts import checkout_chart, list_checkouts
from app.core.db import SessionLocal
from app.models import ShopifyCheckout, now
from app.services.shopify_checkouts import save_checkouts


@unittest.skipUnless(os.getenv("CRM_INTEGRATION_TEST") == "1", "Requires isolated Postgres")
class ProjectTests(unittest.TestCase):
    def test_store_scoped_ids_replays_grouping_and_chart_totals(self):
        with (
            SessionLocal() as db,
            patch(
                "app.services.shopify_checkouts.connection_settings",
                return_value=(("", "", ""), ""),
            ),
        ):
            email = "project-cart@example.test"
            t = datetime(2026, 10, 31, 15, tzinfo=timezone.utc)
            source = {
                "id": 8001,
                "created_at": t,
                "updated_at": t,
                "state": "abandoned",
                "buyer": "Buyer",
                "email": email,
                "phone": "",
                "country": "",
                "items": [{"title": "Part", "sku": "A1", "quantity": 2, "price": "40.00"}],
                "currency": "USD",
                "total": "80.00",
                "shipping_amount": "10.10",
            }

            def push(rows):
                receive(Batch(observed_at=now(), rows=rows), db)

            def listing(**options):
                return list_checkouts(offset=0, limit=99, db=db, **options)

            save_checkouts(
                db,
                [
                    {
                        "id": 8001,
                        "created_at": t.isoformat(),
                        "updated_at": t.isoformat(),
                        "email": email,
                        "total_price": "120.20",
                        "shipping_lines": [{"price": "20.20"}],
                        "currency": "USD",
                        "line_items": [{"title": "Part", "quantity": 4, "price": "25.00"}],
                    }
                ],
            )
            try:
                push([source, {**source, "id": 8002, "total": "100.23", "shipping_amount": None,
                                "items": []}])
                push([source])
                items = listing(**{"start": date(2026, 11, 1), "end": date(2026, 11, 1)})["items"]
                self.assertEqual([r["total"] for r in items], ["120.20", "100.23", "90.10"])
                self.assertEqual([r["shipping_amount"] for r in items], ["20.20", None, "10.10"])
                self.assertEqual(items[0]["items"][0]["line_total"], "100.00")
                self.assertEqual(items[2]["items_total"], "80.00")
                self.assertIsNone(items[2]["adjustment"])
                self.assertEqual(len({r["customer_id"] for r in items}), 1)
                self.assertEqual(len(listing(project="korean_parts")["items"]), 2)
                self.assertEqual(
                    listing(project="korean_parts", amount_order="asc")["items"][0]["id"], "8001"
                )
                for period, begin in [
                    ("week", date(2026, 10, 26)),
                    ("month", date(2026, 11, 1)),
                    ("day", date(2026, 11, 1)),
                ]:
                    pts = checkout_chart(project="korean_parts", period=period, db=db)["points"]
                    self.assertEqual(
                        pts,
                        [{"date": begin, "count": 2, "totals": {"USD": "190.33"}, "unpriced": 0}],
                    )
                push([{**source, "state": "active"}])
                self.assertEqual(listing(project="korean_parts")["total"], 1)
                push(
                    [{**source, "state": "completed"}, {**source, "id": 9000, "state": "completed"}]
                )
                self.assertEqual(listing(project="korean_parts", status="completed")["total"], 1)
                self.assertEqual(listing(project="korean_parts", status="open")["total"], 1)
            finally:
                db.execute(
                    delete(ShopifyCheckout).where(ShopifyCheckout.id.in_([8001, 8002, 9000]))
                )
                db.commit()

    def test_reject_missing_source_credential(self):
        with (
            SessionLocal() as db,
            patch("app.api.korean_parts_checkouts.get_setting", return_value=""),
        ):
            with self.assertRaises(HTTPException) as error:
                source_auth("", db)
            self.assertEqual(error.exception.status_code, 401)
