"""Delete supplier requests only in an isolated, migrated SUPPLY_TEST_DB."""

import json
import os
import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi import BackgroundTasks, HTTPException, Response
from pydantic import ValidationError
from sqlalchemy import text

from app.api import procurement as p
from app.core.db import SessionLocal
from app.services import procurement_sync as sync
from app.services.onec_suppliers import OneCSupplier


class DeleteConfirmationTest(unittest.TestCase):
    def test_explicit_confirmation_required(self):
        for fields in ({}, {"confirmed": False}, {"confirmed": None}, {"confirmed": "true"}):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                p.DeleteRequest(version=1, **fields)
        self.assertIs(p.DeleteRequest(version=1, confirmed=True).confirmed, True)


@unittest.skipUnless(os.getenv("SUPPLY_TEST_DB") == "1", "isolated test database required")
class DeleteRequestTest(unittest.TestCase):
    def set_deletion(self, enabled):
        self.db.execute(
            text("""
                INSERT INTO settings (key,value,is_secret,updated_at)
                VALUES ('procurement_test_delete',CAST(:v AS jsonb),false,now())
                ON CONFLICT (key) DO UPDATE SET value=excluded.value
            """),
            {"v": json.dumps({"enabled": enabled})},
        )
        self.db.commit()

    def setUp(self):
        self.db = self.enterContext(SessionLocal())
        self.set_deletion(True)
        self.addCleanup(self.set_deletion, False)
        self.addCleanup(self.db.rollback)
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

        def catalog(lines):
            for line in lines:
                line["price"] = 15000

        self.enterContext(patch.object(p, "fetch_suppliers", side_effect=directory))
        self.enterContext(patch.object(p, "read_order", return_value=order))
        self.enterContext(patch.object(p, "catalog", side_effect=catalog))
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

    def test_disabled_flag_hides_action_and_rejects_confirmed_delete(self):
        self.assertIs(p.suppliers(self.db)["allow_request_deletion"], True)
        self.set_deletion(False)
        self.assertIs(p.suppliers(self.db)["allow_request_deletion"], False)
        original = p.request_info(self.key, self.db)
        events = self.audit()
        with self.assertRaises(HTTPException) as forbidden:
            self.delete(original["version"])
        self.assertEqual(forbidden.exception.status_code, 403)
        self.assertEqual(p.request_info(self.key, self.db), original)
        self.assertEqual(self.audit(), events)
        self.assertEqual(self.free(), 3)

    def mark_sent(self):
        with patch.object(p, "waiting_payload", return_value=None):
            p.mark_sent(self.key, p.Version(version=1), self.db, self.author, BackgroundTasks())
        return p.request_info(self.key, self.db)

    def test_delete_sent_request_releases_pending_quantity(self):
        sent = self.mark_sent()
        self.assertEqual(self.free(), 3)
        self.delete(sent["version"])
        self.assertEqual(self.free(), 5)
        self.assertEqual(p.requests(self.db, self.sid), [])
        self.assertEqual([event["action"] for event in self.audit()], ["draft", "sent", "delete"])

    def test_queued_status_sync_skips_deleted_request_even_if_order_is_covered(self):
        payload = dict(id=str(self.invoice), number="001", items=[
            dict(part="PART", kind="1", kind_name="OEM", qty=5),
        ])
        with patch.object(p, "waiting_payload", return_value=payload):
            p.mark_sent(self.key, p.Version(version=1), self.db, self.author, BackgroundTasks())
        self.assertEqual(sync.sync_records(self.db, self.key), [(payload, {})])
        self.delete(p.request_info(self.key, self.db)["version"])
        with patch.object(sync, "send_waiting") as send, patch.object(sync, "still_covered", return_value=True):
            sync.sync_waiting(self.key, str(self.actor.id))
            send.assert_not_called()
        self.assertEqual([event["action"] for event in self.audit()], ["draft", "sent", "delete"])

    def test_delete_sent_request_with_receipt_and_refusal_preserves_records_only_for_audit(self):
        def totals():
            row = next(item for item in p.suppliers(self.db)["items"] if item["id"] == self.sid)
            return row["requests"], row["received_value"], row["unpriced"]

        sent = self.mark_sent()
        p.answer(
            self.key, sent["lines"][0]["id"],
            p.Answer(version=sent["version"], promised=1, refused=1, received=1),
            self.db, self.author,
        )
        answered = p.request_info(self.key, self.db)
        before = p.pick_order(self.invoice, self.db, self.sid)["lines"][0]
        self.assertEqual((before["free"], before["received"], before["declined"]), (4, 1, [self.sid]))
        self.assertEqual(totals(), (1, 15000, 0))
        self.delete(answered["version"])
        after = p.pick_order(self.invoice, self.db, self.sid)["lines"][0]
        self.assertEqual((after["free"], after["received"], after["declined"]), (5, 0, []))
        self.assertEqual(after["history"], [])
        self.assertEqual(totals(), (0, 0, 0))
        self.assertEqual(p.requests(self.db, self.sid), [])
        self.assertEqual(p.lines_for(self.db, self.key), answered["lines"])
        self.assertEqual([event["action"] for event in self.audit()], ["draft", "sent", "answer", "delete"])
        with self.assertRaises(HTTPException) as missing:
            p.request_info(self.key, self.db)
        self.assertEqual(missing.exception.status_code, 404)
