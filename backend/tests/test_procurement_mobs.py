"""MOBS eligibility across the picker, invoice detail and draft/send validation."""

import os
import sqlite3
import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import BackgroundTasks, HTTPException, Response

from app.api import procurement as p
from app.core.db import SessionLocal
from app.services.onec_suppliers import OneCSupplier, ProductType


def catalog():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE models (id INTEGER PRIMARY KEY, brand TEXT);
        CREATE TABLE article_models (part_number TEXT COLLATE NOCASE, nomenclature_type TEXT, model_id INT);
        CREATE TABLE articles (part_number TEXT COLLATE NOCASE, nomenclature_type TEXT,
                               english_name TEXT, price_krw INT);
        INSERT INTO models VALUES (1,'Hyundai'), (2,'Kia'), (3,'Other');
        INSERT INTO article_models VALUES
            ('H','MOBS',1), ('K','MOBS',2), ('BOTH','MOBS',1), ('BOTH','MOBS',2),
            ('UNKNOWN','MOBS',3), ('K','OEM',1);
        INSERT INTO articles SELECT DISTINCT part_number,nomenclature_type,'Part',500 FROM article_models;
        INSERT INTO articles VALUES ('EMPTY','MOBS','Kia Hyundai',500);
    """)
    return db


def invoice(number, *parts):
    items = [
        dict(part=part, kind="000000002" if part == "OEM" else "000000001",
             kind_name="OEM" if part == "OEM" else "MOBS", qty=1, received_qty=0)
        for part in parts
    ]
    return p.onec_orders.Summary(
        id=uuid4(), number=number, channel="", date="2026-01-01T00:00:00",
        client="Test", client_code="", project="", amount="1", country="",
        country_name="", status="Готов к закупке", supply_items=items,
    )


class MobsTest(unittest.TestCase):
    def setUp(self):
        self.db = Mock()
        self.details = {}
        vendor_id = uuid4()
        vendor = SimpleNamespace(product_types=[
            ProductType(code="000000001", name="MOBS"), ProductType(code="000000002", name="OEM")
        ])
        record = {"onec_id": vendor_id, "details": self.details}
        self.enterContext(patch.object(p, "one", return_value=record))
        self.enterContext(patch.object(p, "fetch_suppliers", return_value={vendor_id: vendor}))
        self.enterContext(patch.object(p.nomenclature, "connection", side_effect=catalog))
        self.enterContext(patch.object(p, "allocation_history", return_value={}))
        self.mixed = invoice("mixed", "H", "K", "BOTH", "UNKNOWN", "EMPTY", "MISSING", "OEM")
        self.enterContext(patch.object(p, "read_order", return_value=SimpleNamespace(
            **self.mixed.model_dump(), items=self.mixed.supply_items
        )))

    def test_brands_only_limit_mobs_and_preserve_invoice_progress(self):
        for brands, expected in [
            (None, {"H", "K", "BOTH", "OEM"}),
            (["Hyundai"], {"H", "BOTH", "OEM"}),
            (["Kia"], {"K", "BOTH", "OEM"}),
            (["Hyundai", "Kia"], {"H", "K", "BOTH", "OEM"}),
            ([], {"OEM"}),
        ]:
            with self.subTest(brands=brands):
                if brands is not None:
                    self.details["mobs_brands"] = brands
                result = p.pick_order(self.mixed.id, self.db, 1)
                self.assertCountEqual([row["part"] for row in result["lines"]], expected)
                self.assertEqual(result["excluded_count"], 7 - len(expected))
                self.assertEqual((result["procurement"].total, result["procurement"].free), (7, 7))

    def test_picker_keeps_both_compatible_brands_for_single_brand_supplier(self):
        queries = []

        def traced_catalog():
            conn = catalog()
            conn.executescript("""
                INSERT INTO models VALUES (4,' KIA '), (5,' hyundai ');
                INSERT INTO article_models VALUES ('BOTH','MOBS',4), ('BOTH','MOBS',5);
            """)
            conn.set_trace_callback(queries.append)
            return conn

        for brand, part in [("Hyundai", "H"), ("Kia", "K")]:
            with self.subTest(brand=brand), patch.object(p.nomenclature, "connection", side_effect=traced_catalog):
                queries.clear()
                self.details["mobs_brands"] = [brand]
                result = p.pick_order(self.mixed.id, self.db, 1)
                rows = {line["part"]: line for line in result["lines"]}
                self.assertEqual(set(rows), {part, "BOTH", "OEM"})
                self.assertEqual(rows[part]["mobs_brands"], [brand])
                self.assertEqual(rows["BOTH"]["mobs_brands"], ["Hyundai", "Kia"])
                self.assertNotIn("mobs_brands", rows["OEM"])
                self.assertEqual(sum("article_models" in sql.lower() for sql in queries), 1)

    def test_filter_before_pagination_and_count_only_usable_orders(self):
        self.details["mobs_brands"] = ["Hyundai"]
        rows = [invoice("kia", "K"), self.mixed, invoice("reserved", "H", "K"),
                invoice("unknown", "EMPTY"), invoice("shared", "BOTH")]
        history = {order.id: {} for order in rows}
        history[rows[2].id]["H", "MOBS"] = [dict(id=4, stage="draft", asked=1)]
        with (
            patch.object(p, "_selection_batches", return_value=rows),
            patch.object(p, "_reorder_candidates", return_value=[]),
            patch.object(p, "allocation_histories", return_value=history),
        ):
            for page, number in enumerate(["mixed", "shared"], 1):
                result = p.selection_orders(self.db, 1, page=page, page_size=1)
                self.assertEqual(result.total, 2)
                self.assertEqual([row.number for row in result.orders], [number])
            edited = p.selection_orders(self.db, 1, exclude=4)
            self.assertEqual([row.number for row in edited.orders], ["mixed", "reserved", "shared"])

    def test_refused_lines_still_require_a_matching_brand(self):
        self.details["mobs_brands"] = ["Kia"]
        rows = [invoice("hyundai", "H"), invoice("shared", "BOTH")]
        retry = [
            SimpleNamespace(**row.model_dump(), items=row.supply_items, model_dump=row.model_dump)
            for row in rows
        ]
        refusal = dict(stage="sent", supplier_id=2, asked=1, refused=1, promised=0, received=0)
        history = {row.id: {(row.items[0].part, "MOBS"): [refusal]} for row in retry}
        with (
            patch.object(p, "_reorder_candidates", return_value=retry),
            patch.object(p, "allocation_histories", return_value=history),
        ):
            result = p.selection_orders(self.db, 1, status="reorder")
            self.assertEqual([row.number for row in result.orders], ["shared"])

    def test_snapshots_recheck_current_brands_even_for_existing_drafts(self):
        def line(part, kind="MOBS"):
            return p.Selection(invoice=self.mixed.id, part=part, kind=kind, asked=1)

        self.details["mobs_brands"] = ["Kia"]
        selected = [line("BOTH"), line("OEM", "OEM"), line("K")]
        snapshot = p.snapshots(self.db, selected, 1)
        self.assertEqual(snapshot[self.mixed.id]["K", "MOBS"]["price"], 500)
        self.details["mobs_brands"] = ["Hyundai"]
        for part in ("K", "UNKNOWN", "EMPTY", "MISSING"):
            with self.subTest(part=part):
                with self.assertRaises(HTTPException) as conflict:
                    p.snapshots(self.db, [line("BOTH"), line(part)], 1)
                self.assertEqual(conflict.exception.status_code, 409)


@unittest.skipUnless(os.getenv("SUPPLY_TEST_DB") == "1", "isolated test database required")
class MobsWorkflowTest(unittest.TestCase):
    def test_supplier_settings_and_stale_draft(self):
        vendor = OneCSupplier(
            id=uuid4(), code="test", name="MOBS Test", first_name="", last_name="",
            address1="", phones=[], notes="", product_types=[dict(code="000000001", name="MOBS")],
        )
        order = invoice("test", "K")
        detail = SimpleNamespace(**order.model_dump(), items=order.supply_items)
        actor = SimpleNamespace(id=uuid4())

        def directory(db):
            db.commit()
            return {vendor.id: vendor}

        with (
            SessionLocal() as db,
            patch.object(p, "fetch_suppliers", side_effect=directory),
            patch.object(p, "read_order", return_value=detail),
            patch.object(p.nomenclature, "connection", side_effect=catalog),
        ):
            def refresh():
                rows = p.refresh_suppliers(db, Response())["items"]
                return next(item for item in rows if item["onec_id"] == vendor.id)

            def save(**fields):
                row = refresh()
                p.save_supplier(p.Supplier(name=vendor.name, version=row["version"], **fields), db, row["id"])
                return refresh()["details"]

            supplier_id = refresh()["id"]
            self.assertEqual(save(mobs_brands=["Kia"])["mobs_brands"], ["Kia"])
            self.assertEqual(save(brand="Excel")["mobs_brands"], ["Kia"])
            doc = p.Draft(
                supplier_id=supplier_id, owner="Test", day=date.today(), due=date.today(),
                header=dict(buyer="Test", vendor=vendor.name, brand="Excel", phone="000"),
                lines=[dict(invoice=order.id, part="K", kind="MOBS", asked=1)],
            )
            key = p.draft(doc, db, actor)["id"]
            doc.version = 1
            self.assertEqual(p.excel(key, db).body[:2], b"PK")
            self.assertEqual(save(mobs_brands=["Hyundai"])["mobs_brands"], ["Hyundai"])
            for operation in (
                lambda: p.draft(doc, db, actor, key),
                lambda: p.excel(key, db),
                lambda: p.mark_sent(key, p.Version(version=1), db, actor, BackgroundTasks()),
            ):
                with self.assertRaises(HTTPException) as error:
                    operation()
                self.assertEqual(error.exception.status_code, 409)
                self.assertIn("MOBS", error.exception.detail)
                db.rollback()
                self.assertEqual(p.request_info(key, db)["stage"], "draft")
            self.assertEqual(save(mobs_brands=[])["mobs_brands"], [])
            vendor.product_types = [ProductType(code="000000002", name="OEM")]
            with self.assertRaises(HTTPException) as error:
                save(mobs_brands=["Kia"])
            self.assertEqual(error.exception.status_code, 409)
            db.rollback()
            self.assertEqual(refresh()["details"]["mobs_brands"], [])
