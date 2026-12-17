"""Supplier transport and identity. DB tests run only on a throwaway database."""

import os
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
from fastapi import HTTPException, Response

from app.api import procurement as p
from app.core.db import SessionLocal
from app.services import onec_suppliers as service


def example(**kwargs):
    return dict(
        id=str(uuid4()), product_types=[dict(code="01", name="A")], code="001", name="Example", first_name="가", last_name="",
        address1="서울", phones=["001", "002"], notes="Строка 1\nСтрока 2",
    ) | kwargs


class TransportTest(unittest.TestCase):
    def fetch(self, data, status=200):
        endpoint = "https://test.invalid/base/hs/koravto/suppliers"
        response = httpx.Response(status, json=data, request=httpx.Request("GET", endpoint))
        db = Mock()
        with (
            patch.object(service, "connection_settings", return_value=(
                ("https://test.invalid/base/hs/koravto/customers", "user", "test"), None
            )),
            patch.object(httpx, "get", return_value=response) as get,
        ):
            result = service.fetch_suppliers(db)
            db.commit.assert_called_once()
            self.assertEqual(get.call_args.args[0], endpoint)
            self.assertFalse(get.call_args.kwargs["follow_redirects"])
            self.assertFalse(get.call_args.kwargs["trust_env"])
            return result

    def test_contacts(self):
        value = example()
        item, = self.fetch({"suppliers": [value]}).values()
        self.assertEqual(value, item.model_dump(mode="json"))
        self.assertFalse(self.fetch({"suppliers": []}))

    def test_types_and_legacy(self):
        old = example()
        del old["product_types"]
        current = example(product_types=[dict(code=" 01 ", name=" A "), dict(code="02", name="B")])
        result = self.fetch({"suppliers": [old, current, example(product_types=[])]})
        legacy, linked, empty = result.values()
        self.assertIsNone(legacy.product_types)
        self.assertEqual([(t.code, t.name) for t in linked.product_types], [("01", "A"), ("02", "B")])
        self.assertEqual(empty.product_types, [])

    def test_rejects_bad_responses(self):
        a = example()
        for data, status, expected in [
            ({}, 404, 503), ({}, 403, 403), ({}, 500, 502), ({}, 200, 502),
            ({"suppliers": [a, a]}, 200, 502),
            ({"suppliers": [example(id="bad")]}, 200, 502),
            ({"suppliers": [example(product_types=[{"name": "A"}])]}, 200, 502),
        ]:
            with self.assertRaises(HTTPException) as error:
                self.fetch(data, status)
            self.assertEqual(error.exception.status_code, expected)

    @unittest.skipUnless(os.getenv("SUPPLY_TEST_DB") == "1", "isolated test database required")
    def test_sync(self):
        response = Response()
        a, b = [service.OneCSupplier(**example(code=code)) for code in ("001", "002")]

        with SessionLocal() as db, patch.object(p, "fetch_suppliers") as fetch:
            def read(*items):
                fetch.return_value = {v.id: v for v in items}
                return {v["onec_id"]: v for v in p.refresh_suppliers(db, response)["items"]
                        if v["onec_id"]}

            local = p.save_supplier(p.Supplier(name=a.name), db)
            values = read(a, b)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            row = values[a.id]
            self.assertNotEqual(row["id"], values[b.id]["id"])
            self.assertNotEqual(row["id"], local["id"])
            self.assertEqual(row["onec"]["phones"], a.phones)
            self.assertEqual(row["onec"]["notes"], a.notes)
            self.assertEqual(row["onec"]["product_types"], [dict(code="01", name="A")])
            self.assertNotIn("product_types", row["details"])
            self.assertNotIn("notes", row["details"])
            self.assertFalse(row["details"]["phone"])
            self.assertEqual(read(a, b)[a.id]["version"], row["version"])
            with self.assertRaises(HTTPException):
                p.save_supplier(p.Supplier(name="Changed", version=row["version"]), db, row["id"])
            db.rollback()
            p.save_supplier(p.Supplier(name=a.name, brand="Test", version=row["version"]), db, row["id"])
            a.name, a.notes = "Renamed", "New"
            values = read(a)
            self.assertEqual(values[a.id]["id"], row["id"])
            self.assertEqual(values[a.id]["details"]["brand"], "Test")
            self.assertEqual(values[a.id]["name"], a.name)
            self.assertEqual(values[a.id]["onec"]["notes"], "New")
            self.assertNotIn("onec", values[b.id])
            fetch.side_effect = HTTPException(503, "retry")
            result = p.refresh_suppliers(db, response)
            self.assertEqual(result["onec_error"], "retry")
            self.assertTrue(all("onec" not in v for v in result["items"]))
