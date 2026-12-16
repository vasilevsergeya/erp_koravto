"""Run with a dedicated migrated test database, SUPPLY_TEST_DB=1."""

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

from fastapi import HTTPException

from app.api import procurement as p
from app.core.db import SessionLocal


class SupplyTest(unittest.TestCase):
    def test_excel(self):
        item = dict(part="00100", kind="A", name="=1+2", asked=2)
        header = dict(buyer="Test", phone="000", vendor="Vendor", brand="Brand")
        data = p.supply_excel(header, date(2026, 1, 1), [item, item])
        with ZipFile(BytesIO(data)) as book:
            sheet = book.read("xl/worksheets/sheet1.xml")
            strings = book.read("xl/sharedStrings.xml").decode()
            self.assertIn("00100", strings)
            self.assertIn("증표번호", strings)
            self.assertIn(b"<v>4</v>", sheet)
            self.assertNotIn(b"<f>", sheet)
            self.assertIn(b"FFFFFF00", book.read("xl/styles.xml"))

    def test_receipts(self):
        line = dict(qty=10, onec=3)
        sent = dict(stage="sent", asked=7, promised=5, received=3, refused=1, supplier_id=1)
        state = p.availability(line, [sent, dict(stage="draft", asked=1)])
        self.assertEqual(
            (state["free"], state["waiting"], state["pending"], state["declined"]), (3, 2, 1, [1])
        )

    @unittest.skipUnless(os.getenv("SUPPLY_TEST_DB") == "1", "isolated test database required")
    def test_workflow(self):
        actor = SimpleNamespace(id=uuid4())
        invoice = uuid4()
        item = SimpleNamespace(
            part="0001", kind_name="A", kind="1", description="PART", qty=2, received_qty=0
        )
        order = SimpleNamespace(
            id=invoice,
            number="001",
            client="test",
            closed=False,
            status="Заказ принят",
            receipt_status="ok",
            items=[item, item],
        )
        with (
            SessionLocal() as db,
            patch.object(p, "read_order", return_value=order),
            patch.object(p, "catalog"),
        ):

            def supplier():
                return p.save_supplier(p.Supplier(name=str(uuid4())), db)["id"]

            a, b = supplier(), supplier()
            doc = p.Draft(
                supplier_id=a,
                day=date.today(),
                due=date.today(),
                owner="test",
                header=dict(buyer="test", brand="test", vendor="test", phone="000"),
                lines=[dict(invoice=invoice, part="0001", kind="A", asked=4)],
            )

            def create(_):
                with SessionLocal() as session:
                    try:
                        return p.draft(doc, session, actor)["id"]
                    except HTTPException as exc:
                        self.assertEqual(exc.status_code, 409)
                        return None

            with ThreadPoolExecutor(2) as pool:
                keys = list(filter(None, pool.map(create, range(2))))
            self.assertEqual(len(keys), 1)
            key = keys[0]
            self.assertEqual(p.requests(db, a)[0]["asked"], 4)
            self.assertEqual(p.pick_order(invoice, db)["lines"][0]["free"], 0)
            self.assertEqual(p.pick_order(invoice, db, key)["lines"][0]["free"], 4)
            self.assertEqual(p.excel(key, db).body[:2], b"PK")
            doc.version = 1
            p.draft(doc, db, actor, key)
            with self.assertRaises(HTTPException):
                p.mark_sent(key, p.Version(version=1), db, actor)
            db.rollback()
            p.mark_sent(key, p.Version(version=2), db, actor)
            line = p.request_info(key, db)["lines"][0]
            p.answer(
                key, line["id"], p.Answer(version=3, promised=2, refused=2, received=1), db, actor
            )
            self.assertEqual(p.pick_order(invoice, db)["lines"][0]["free"], 2)
            doc.lines[0].asked = 2
            with self.assertRaises(HTTPException):
                p.draft(doc, db, actor)
            db.rollback()
            doc.supplier_id = b
            other = p.draft(doc, db, actor)["id"]
            p.cancel(other, p.Version(version=1), db, actor)
            self.assertEqual(p.pick_order(invoice, db)["lines"][0]["free"], 2)
            self.assertTrue(p.suppliers(db)["items"])
