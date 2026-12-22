"""Delete supplier requests only in an isolated, migrated SUPPLY_TEST_DB."""

import os
import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi import BackgroundTasks, HTTPException, Response
from pydantic import ValidationError

from app.api import procurement as p
from app.core.db import SessionLocal
from app.services.onec_suppliers import OneCSupplier


class DeleteConfirmationTest(unittest.TestCase):
    def test_explicit_confirmation_required(self):
        for fields in ({}, {"confirmed": False}, {"confirmed": None}, {"confirmed": "true"}):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                p.DeleteRequest(version=1, **fields)
        self.assertIs(p.DeleteRequest(version=1, confirmed=True).confirmed, True)


@unittest.skipUnless(os.getenv("SUPPLY_TEST_DB") == "1", "isolated test database required")
class DeleteRequestTest(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(SessionLocal())
        self.author = SimpleNamespace(id=uuid4())
        self.actor = SimpleNamespace(id=uuid4())
        self.invoice = uuid4()
        vendor = OneCSupplier(
            id=uuid4(), code="test", name=str(uuid4()), first_name="", last_name="",
            address1="", phones=[], notes="", product_types=[dict(code="1", name="OEM")],
        )
        order = SimpleNamespace(
            id=self.invoice, number="001", client="Test", status="Заказ принят",
            items=[SimpleNamespace(part="PART", kind="1", kind_name="OEM", qty=5, received_qty=0)],
        )

        def directory(db):
            db.commit()
            return {vendor.id: vendor}

        self.enterContext(patch.object(p, "fetch_suppliers", side_effect=directory))
        self.enterContext(patch.object(p, "read_order", return_value=order))
        self.enterContext(patch.object(p, "catalog"))
        rows = p.refresh_suppliers(self.db, Response())["items"]
        self.sid = next(row["id"] for row in rows if row["onec_id"] == vendor.id)
        self.draft = p.Draft(
            supplier_id=self.sid, owner="Test", day=date.today(), due=date.today(),
            header=dict(buyer="Test", vendor=vendor.name, brand="OEM", phone="000"),
            lines=[dict(invoice=self.invoice, part="PART", kind="OEM", asked=2)],
        )
        self.key = p.draft(self.draft, self.db, self.author)["id"]

    def delete(self, version):
        body = p.DeleteRequest(version=version, confirmed=True)
        with (
            patch.object(p, "fetch_suppliers") as fetch,
            patch.object(p, "read_order") as read,
            patch.object(p, "sync_waiting") as sync,
            patch("httpx.Client.send", side_effect=AssertionError("Unexpected HTTP request")) as send,
        ):
            try:
                p.delete_request(self.key, body, self.db, self.actor)
            finally:
                self.db.rollback()  # Check committed state and release any locks on a failed attempt.
                for external in (fetch, read, sync, send):
                    external.assert_not_called()

    def free(self):
        return p.pick_order(self.invoice, self.db, self.sid)["lines"][0]["free"]

    def audit(self):
        return p.rows(
            self.db,
            "SELECT action,actor FROM supply_event WHERE request_id=:key ORDER BY id",
            key=self.key,
        )

    def test_delete_draft_releases_only_its_reservation_and_preserves_audit(self):
        other = p.draft(self.draft, self.db, self.author)["id"]
        unchanged = p.request_info(other, self.db)
        original = p.request_info(self.key, self.db)
        self.assertEqual(self.free(), 1)
        self.delete(original["version"])
        self.assertEqual(self.free(), 3)
        self.assertEqual(p.request_info(other, self.db), unchanged)
        visible = p.requests(self.db, self.sid)
        self.assertEqual([(row["id"], row["total"]) for row in visible], [(other, 1)])
        self.assertEqual(p.requests(self.db, self.sid, stage="cancelled"), [])
        with self.assertRaises(HTTPException) as missing:
            p.request_info(self.key, self.db)
        self.assertEqual(missing.exception.status_code, 404)
        self.db.rollback()
        with self.assertRaises(HTTPException) as repeated:
            self.delete(original["version"])
        self.assertEqual(repeated.exception.status_code, 404)
        stored = p.one(self.db, "SELECT * FROM supply_request WHERE id=:key", key=self.key)
        self.assertEqual(stored["stage"], "cancelled")
        self.assertEqual(stored["author"], str(self.author.id))
        self.assertEqual(p.lines_for(self.db, self.key), original["lines"])
        self.assertEqual(self.audit(), [
            {"action": "draft", "actor": str(self.author.id)},
            {"action": "delete", "actor": str(self.actor.id)},
        ])

    def test_cancelled_remains_visible_until_explicitly_deleted(self):
        p.cancel(self.key, p.Version(version=1), self.db, self.author)
        cancelled = p.request_info(self.key, self.db)
        self.assertEqual(cancelled["stage"], "cancelled")
        self.assertEqual([row["id"] for row in p.requests(self.db, self.sid, stage="cancelled")], [self.key])
        self.assertEqual(self.free(), 5)
        self.delete(cancelled["version"])
        self.assertEqual(self.free(), 5)
        self.assertEqual(p.requests(self.db, self.sid), [])
        self.assertEqual(p.requests(self.db, self.sid, stage="cancelled"), [])
        self.assertEqual([event["action"] for event in self.audit()], ["draft", "cancel", "delete"])
        with self.assertRaises(HTTPException) as missing:
            p.request_info(self.key, self.db)
        self.assertEqual(missing.exception.status_code, 404)

    def test_stale_confirmation_does_not_delete_updated_draft(self):
        self.draft.version = 1
        self.draft.lines[0].asked = 4
        p.draft(self.draft, self.db, self.author, self.key)
        current = p.request_info(self.key, self.db)
        events = self.audit()
        with self.assertRaises(HTTPException) as stale:
            self.delete(1)
        self.assertEqual(stale.exception.status_code, 409)
        self.assertEqual(self.audit(), events)
        self.assertEqual(p.request_info(self.key, self.db), current)
        self.assertEqual(self.free(), 1)

    def test_sent_request_cannot_be_deleted_even_with_current_version(self):
        with patch.object(p, "waiting_payload", return_value=None):
            p.mark_sent(self.key, p.Version(version=1), self.db, self.author, BackgroundTasks())
        sent = p.request_info(self.key, self.db)
        events = self.audit()
        with self.assertRaises(HTTPException) as conflict:
            self.delete(sent["version"])
        self.assertEqual(conflict.exception.status_code, 409)
        self.assertEqual(p.request_info(self.key, self.db), sent)
        self.assertEqual(self.audit(), events)
        self.assertEqual(self.free(), 3)
