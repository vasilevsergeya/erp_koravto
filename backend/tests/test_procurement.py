"""Run with a dedicated migrated test database, SUPPLY_TEST_DB=1."""

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4
from zipfile import ZipFile

from fastapi import HTTPException, Response

from app.api import procurement as p
from app.core.db import SessionLocal
from app.services.onec_suppliers import OneCSupplier, ProductType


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

    def test_mixed_order(self):
        invoice, vendor = uuid4(), uuid4()
        def item(code, kind, part="001"):
            return SimpleNamespace(
                part=part, kind=code, kind_name=kind, description="Part", qty=3, received_qty=1
            )
        order = SimpleNamespace(
            id=invoice, number="42", client="Test", closed=False, status="", receipt_status="ok",
            items=[item("001", "A"), item("001", "A"), item("002", "B"), item("003", "C"),
                   item("", "A", "002"), item("001", "X", "003"), item("002", "X", "003")],
        )
        entry = SimpleNamespace(product_types=[
            ProductType(code="001", name="Old name"), ProductType(code="003", name="C")
        ])
        db = Mock()
        with (
            patch.object(p, "one", return_value={"onec_id": vendor}) as record,
            patch.object(p, "fetch_suppliers", return_value={vendor: entry}) as fetch,
            patch.object(p, "read_order", return_value=order) as read,
            patch.object(p, "catalog"),
            patch.object(p, "allocation_history", return_value={("001", k): [] for k in "ABC"}),
        ):
            result = p.pick_order(invoice, db, 1)
            self.assertEqual(result["excluded_count"], 3)
            self.assertEqual([(r["part"], r["kind"], r["free"]) for r in result["lines"]],
                             [("001", "A", 4), ("001", "C", 2)])
            selection = p.Selection(invoice=invoice, part="001", kind="B", asked=1)
            with self.assertRaises(HTTPException) as error:
                p.snapshots(db, [selection], 1)
            self.assertEqual(error.exception.status_code, 409)
            entry.product_types = [ProductType(code="002", name="B")]
            self.assertEqual([r["kind"] for r in p.pick_order(invoice, db, 1)["lines"]], ["B"])
            entry.product_types = [ProductType(code="004", name="D")]
            self.assertFalse(p.pick_order(invoice, db, 1)["lines"])
            read.reset_mock()
            for types in ([], None, [ProductType(code="", name="A")]):
                entry.product_types = types
                with self.assertRaises(HTTPException) as error:
                    p.pick_order(invoice, db, 1)
                self.assertEqual(error.exception.status_code, 409)
            fetch.return_value = {}
            with self.assertRaises(HTTPException):
                p.pick_order(invoice, db, 1)
            record.return_value = {"onec_id": None}
            with self.assertRaises(HTTPException):
                p.pick_order(invoice, db, 1)
            read.assert_not_called()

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
            patch.object(p, "fetch_suppliers") as fetch,
        ):
            vendors = [
                OneCSupplier(id=uuid4(), code=str(i), name=str(uuid4()), first_name="",
                             last_name="", phones=[], address1="", notes="",
                             product_types=[dict(code="1", name="A")])
                for i in range(2)
            ]
            def directory(session):
                session.commit()
                return {v.id: v for v in vendors}
            fetch.side_effect = directory
            linked = {r["onec_id"]: r["id"] for r in p.refresh_suppliers(db, Response())["items"]}
            a, b = [linked[v.id] for v in vendors]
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
            self.assertEqual(p.pick_order(invoice, db, a)["lines"][0]["free"], 0)
            self.assertEqual(p.pick_order(invoice, db, a, key)["lines"][0]["free"], 4)
            self.assertEqual(p.excel(key, db).body[:2], b"PK")
            doc.version = 1
            p.draft(doc, db, actor, key)
            with self.assertRaises(HTTPException):
                p.mark_sent(key, p.Version(version=1), db, actor)
            db.rollback()
            vendors[0].product_types = [ProductType(code="2", name="B")]
            doc.version = 2
            for operation in (lambda: p.draft(doc, db, actor, key),
                              lambda: p.excel(key, db),
                              lambda: p.mark_sent(key, p.Version(version=2), db, actor)):
                with self.assertRaises(HTTPException) as error:
                    operation()
                self.assertEqual(error.exception.status_code, 409)
                db.rollback()
                self.assertEqual(p.request_info(key, db)["version"], 2)
            vendors[0].product_types = [ProductType(code="1", name="A")]
            p.mark_sent(key, p.Version(version=2), db, actor)
            vendors[0].product_types = []
            self.assertEqual(p.excel(key, db).body[:2], b"PK")
            vendors[0].product_types = [ProductType(code="1", name="A")]
            line = p.request_info(key, db)["lines"][0]
            p.answer(
                key, line["id"], p.Answer(version=3, promised=2, refused=2, received=1), db, actor
            )
            self.assertEqual(p.pick_order(invoice, db, a)["lines"][0]["free"], 2)
            doc.lines[0].asked = 2
            with self.assertRaises(HTTPException):
                p.draft(doc, db, actor)
            db.rollback()
            doc.supplier_id = b
            other = p.draft(doc, db, actor)["id"]
            p.cancel(other, p.Version(version=1), db, actor)
            self.assertEqual(p.pick_order(invoice, db, a)["lines"][0]["free"], 2)
            self.assertTrue(p.suppliers(db)["items"])
