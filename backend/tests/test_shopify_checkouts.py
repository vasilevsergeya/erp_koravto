import os
import unittest
from unittest.mock import patch

import httpx
from sqlalchemy import func, select

from app.api.shopify_checkouts import list_checkouts
from app.core.db import SessionLocal
from app.integrations.shopify_checkouts import SHOP
from app.models import (
    Customer,
    CustomerIdentity,
    CustomerOneCLink,
    ShopifyCheckout,
    ShopifySync,
    now,
)
from app.services.shopify_checkouts import save_checkouts, sync_page


def sample(pk, email="", phone="", **extra):
    return {
        "id": pk,
        "created_at": "2026-11-01T08:00:00Z",
        "updated_at": "2026-11-01T09:00:00Z",
        "email": email,
        "phone": phone,
        "shipping_address": {"country_code": "US"},
        "line_items": [{"title": "Part", "sku": "A1", "quantity": 2, "price": "3.50"}],
        "total_price": "7.00",
        "currency": "USD",
        **extra,
    }


@unittest.skipUnless(os.getenv("CRM_INTEGRATION_TEST") == "1", "Requires isolated Postgres")
class CheckoutTests(unittest.TestCase):
    def test_matches_existing_and_new_profiles_and_conflict(self):
        with (
            SessionLocal() as db,
            patch(
                "app.services.shopify_checkouts.connection_settings",
                return_value=(("a", "b", "c"), "test"),
            ),
        ):
            before = db.scalar(select(func.count()).select_from(Customer))
            first = Customer(name="First")
            second = Customer(name="Second")
            db.add_all([first, second])
            db.flush()
            db.add_all(
                [
                    CustomerIdentity(customer_id=first.id, type="phone", value="+12025550103"),
                    CustomerIdentity(
                        customer_id=second.id, type="email", value="other@example.test"
                    ),
                    CustomerOneCLink(
                        customer_id=first.id,
                        config="test",
                        account_id="a",
                        lookup_phone="",
                        snapshot={"emails": ["cached@example.test"]},
                    ),
                ]
            )
            rows = [
                sample(101, " New@example.test ", "(202) 555-0103"),
                sample(102, "NEW@example.test"),
                sample(103, "other@example.test", "+12025550103"),
                sample(104, "cached@example.test"),
                sample(105, "fresh@example.test"),
                sample(106, customer={"id": 123}),
                sample(107, customer={"id": 123}),
                sample(108),
            ]
            save_checkouts(db, rows)
            save_checkouts(db, rows)
            self.assertEqual(db.scalar(select(func.count()).select_from(Customer)), before + 4)
            for key in [101, 102, 104]:
                self.assertEqual(db.get(ShopifyCheckout, ("fuelparts", key)).customer_id, first.id)
            self.assertEqual(db.get(ShopifyCheckout, ("fuelparts", 103)).match_state, "conflict")
            self.assertIsNone(db.get(ShopifyCheckout, ("fuelparts", 103)).customer_id)
            self.assertEqual(
                db.get(ShopifyCheckout, ("fuelparts", 106)).customer_id, db.get(ShopifyCheckout, ("fuelparts", 107)).customer_id
            )
            self.assertEqual(db.get(ShopifyCheckout, ("fuelparts", 108)).match_state, "no_contact")
            save_checkouts(
                db, [sample(101, "new@example.test", completed_at="2026-11-01T09:00:00Z")]
            )
            page = list_checkouts(status="completed", offset=0, limit=5, db=db)
            self.assertEqual(page["total"], 1)
            self.assertEqual(page["items"][0]["items"][0]["quantity"], 2)
            self.assertEqual(page["items"][0]["customer_id"], first.id)

    def test_page_checkpoint_error_and_resume(self):
        import app.services.shopify_checkouts as svc

        with (
            patch.object(svc, "get_setting", return_value="token"),
            patch.object(svc, "read_page") as fetch,
        ):
            fetch.return_value = ([sample(201, "resume@example.test")], "cursor")
            sync_page()
            with SessionLocal() as db:
                cutoff = db.get(ShopifySync, SHOP).window_end
            fetch.side_effect = httpx.ConnectError("interrupted")
            sync_page()
            with SessionLocal() as db:
                state = db.get(ShopifySync, SHOP)
                self.assertEqual(state.cursor, "cursor")
                self.assertIsNone(state.synced_through)
                state.next_run = now()
                db.commit()
            fetch.side_effect = None
            fetch.return_value = ([], None)
            sync_page()
            self.assertEqual(fetch.call_args.args[2], "cursor")
            sync_page()
            with SessionLocal() as db:
                state = db.get(ShopifySync, SHOP)
                self.assertEqual(state.synced_through, cutoff)
                self.assertIsNone(state.error)
                self.assertIsNone(state.window_end)
                self.assertGreater(state.next_run, now())
