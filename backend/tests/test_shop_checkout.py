"""Transactional checkout against a disposable PostgreSQL DB and a tiny catalog."""

import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select
from starlette.requests import Request

from app.core.db import SessionLocal
from app.models import CustomerIdentity, User, now
from app.shop import api, catalog, orders
from app.shop.models import Order, Stock
from isolated_database import isolated_database

REQUEST = Request({"type": "http", "headers": []})
RATE = {
    "code": "FEDEX_IE",
    "name": "FedEx International Economy",
    "freight": 400,
    "duties": 20,
    "packing": {"package_count": 1},
}
ADDRESS = {
    "country_code": "NL",
    "city": "Amsterdam",
    "address1": "Damrak 1",
    "postal_code": "1012LG",
}


@unittest.skipUnless(
    os.getenv("CRM_INTEGRATION_TEST") == "1", "requires a disposable PostgreSQL database"
)
class ShopTest(unittest.TestCase):
    def test_guest_stock_capture_credit_refund(self):
        with isolated_database(), tempfile.TemporaryDirectory() as work:
            path = Path(work) / "catalog.sqlite"
            with sqlite3.connect(path) as db:
                db.execute("""CREATE TABLE articles(part_number TEXT COLLATE NOCASE,nomenclature_type TEXT,
                    english_name TEXT,sale_price_usd REAL,net_weight_kg REAL,length_cm REAL,width_cm REAL,height_cm REAL,
                    hs_code TEXT,model_count INTEGER, stock_qty INTEGER)""")
                db.executemany(
                    "INSERT INTO articles VALUES (?,?,?,?,1,2,3,4,'',0,?)",
                    [
                        ("PART", "MOBS", "Part M", 1.25, None),
                        ("UNPRICED", "MOBS", "Awaiting price", None, None),
                        ("PART", "RENAULT", "Part R", 1.25, 2),
                    ],
                )
            with patch("app.api.nomenclature.CATALOG", path):
                self.exercise()

    def exercise(self):
        def draft(qty=2):
            with SessionLocal() as db, patch.object(orders, "provider", return_value=[RATE]):
                body = api.Cart(
                    items=[{"number": "PART", "kind": "RENAULT", "qty": qty}], address=ADDRESS
                )
                return orders.quote(db, body)["ticket"]

        def place(ticket, use_credit=False):
            body = api.Checkout(
                email="TEST@example.test",
                name="Test Buyer",
                phone="+12025550101",
                ticket=ticket,
                service=RATE["code"],
                use_credit=use_credit,
            )
            with SessionLocal() as db:
                try:
                    return orders.checkout(db, body, REQUEST)
                except HTTPException as e:
                    return e.status_code

        with SessionLocal() as db:
            self.assertTrue(catalog.part(db, "UNPRICED", "MOBS")["available"])
            with self.assertRaises(HTTPException) as unavailable:
                orders.quote(
                    db,
                    api.Cart(
                        items=[{"number": "UNPRICED", "kind": "MOBS", "qty": 1}], address=ADDRESS
                    ),
                )
            self.assertEqual(unavailable.exception.status_code, 409)
            items = catalog.search(db, "part", "", "")["items"]
            self.assertEqual(
                [(i["kind"], i["quantity"]) for i in items], [("MOBS", None), ("RENAULT", 2)]
            )
        tickets = [draft(), draft()]
        with ThreadPoolExecutor(2) as pool:
            result = list(pool.map(place, tickets))
        self.assertIn(409, result)
        idx = next(i for i, v in enumerate(result) if isinstance(v, str))
        ident = result[idx]
        self.assertEqual(place(tickets[idx]), ident)
        with SessionLocal() as db:
            self.assertEqual(db.get(Stock, ("PART", "RENAULT")).quantity, 0)
            row = db.get(Order, ident)
            row.expires = now() - timedelta(seconds=1)
            db.commit()
            self.assertEqual(orders.pay(db, ident, "sync")["state"], "expired")
            self.assertEqual(db.get(Stock, ("PART", "RENAULT")).quantity, 2)
        ident = place(draft())
        remote = {"id": "TESTPAYPAL", "state": "APPROVED", "capture_id": None, "approval_url": None}
        with (
            SessionLocal() as db,
            patch.object(
                orders,
                "provider",
                side_effect=[
                    remote,
                    remote,
                    {**remote, "state": "COMPLETED", "capture_id": "TESTCAPTURE"},
                ],
            ) as provider,
        ):
            self.assertEqual(orders.pay(db, ident, "start")["state"], "awaiting_payment")
            self.assertEqual(orders.pay(db, ident, "sync")["state"], "paid")
            self.assertEqual(orders.pay(db, ident, "sync")["state"], "paid")
            self.assertEqual(provider.call_count, 3)
            identity = db.scalar(
                select(CustomerIdentity).where(CustomerIdentity.value == "test@example.test")
            )
            self.assertEqual(db.get(Order, ident).customer_id, identity.customer_id)
            staff = User(email="manager@example.test", password_hash="unused", role="admin")
            db.add(staff)
            db.commit()
            credit = api.CreditInput(id=uuid4(), amount=100)
            api.credit_unused(ident, credit, db, staff)
            api.credit_unused(ident, credit, db, staff)
            change = api.Fulfillment(number="PART", kind="RENAULT", status="unavailable")
            api.update_line(ident, change, db, staff)
            api.update_line(ident, change, db, staff)
            # Two parts + shipping + duties. The previous manual credit counts toward the total.
            self.assertEqual(orders.balance(db, identity.customer_id), 670)
            sku = db.get(Stock, ("PART", "RENAULT"))
            sku.quantity = 2
            db.commit()
            ticket = draft(1)
            self.assertEqual(place(ticket, True), 401)
            with patch("app.shop.orders.signed_in", return_value=identity):
                second = place(ticket, True)
            self.assertEqual(db.get(Order, second).state, "paid")
            self.assertEqual(orders.balance(db, identity.customer_id), 125)
            with patch("app.shop.accounts.signed_in", return_value=identity):
                refund = api.RefundRequest(id=uuid4(), amount=100)
                api.refund(refund, REQUEST, db)
                api.refund(refund, REQUEST, db)
                self.assertEqual(orders.balance(db, identity.customer_id), 25)
                with self.assertRaises(HTTPException):
                    api.refund(api.RefundRequest(id=uuid4(), amount=26), REQUEST, db)
                data = api.account(REQUEST, db)
                self.assertEqual(len(data["orders"]), 3)
                self.assertEqual(len(data["refunds"]), 1)
