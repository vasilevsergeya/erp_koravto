"""Run with a dedicated migrated test database, SUPPLY_TEST_DB=1."""

import asyncio
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4
from zipfile import ZipFile

import httpx
from fastapi import BackgroundTasks, HTTPException, Response
from pydantic import ValidationError

from app.api import procurement as p
from app.core.db import SessionLocal
from app.services import procurement_sync as sync
from app.services.onec_suppliers import OneCSupplier, ProductType


class SupplyTest(unittest.TestCase):
    @staticmethod
    def summary(n, status="Заказ принят", kind="A", received=0):
        return p.onec_orders.Summary(
            id=uuid4(), number=str(n), channel="", date="2026-01-01T00:00:00",
            client="Test", client_code="", project="", amount="1", country="",
            country_name="", status=status,
            supply_items=[dict(part="PART", kind=kind, kind_name=kind, qty=2, received_qty=received)],
        )

    def test_selection_ready_and_accepted_filters(self):
        rows = [self.summary(i, "Готов к закупке") for i in range(17)]
        rows[0].project = "Shopify"
        rows[0].channel = "#7020"
        with (
            patch.object(p, "supplier_types", return_value=p.SupplierTypes({"A"})),
            patch.object(p, "_reorder_candidates", return_value=[]) as retry,
            patch.object(p, "allocation_histories", side_effect=lambda _, ids: {i: {} for i in ids}),
            patch.object(p.onec_orders, "order_connection"),
            patch.object(p.onec_orders, "fetch_connected", return_value=dict(
                orders=rows, page=1, page_size=100, total=len(rows),
                filters=dict(statuses=["Готов к закупке", "Заказ принят"], projects=[], countries=[]),
            )) as read,
        ):
            first = p.selection_orders(None, 1, status="Готов к закупке")
            self.assertEqual(read.call_args.args[1]["status"], "Готов к закупке")
            self.assertEqual((first.page_size, len(first.orders), first.total), (16, 16, 17))
            self.assertEqual((first.orders[0].project, first.orders[0].channel), ("Shopify", "#7020"))
            last = p.selection_orders(None, 1, page=2, status="Готов к закупке")
            self.assertEqual([o.id for o in last.orders], [rows[-1].id])
            retry.assert_not_called()
            read.return_value.update(orders=[], total=0)
            self.assertEqual(p.selection_orders(None, 1).total, 0)
            self.assertEqual(read.call_args.args[1]["status"], "Готов к закупке")
            retry.assert_called_once_with(None, "")
            read.return_value.update(orders=[self.summary(100)], total=1)
            accepted = p.selection_orders(None, 1, status="accepted_reorder")
            self.assertEqual(read.call_args.args[1]["status"], "Заказ принят")
            self.assertEqual(accepted.total, 1)
            self.assertEqual(retry.call_count, 2)

    def test_selection_reorders_and_ready_paginated_together_by_default(self):
        # The first 100 rows have no stock for this vendor. A promoted order
        # can also be present in the regular stream and must appear only once.
        regular = [self.summary(i, "Готов к закупке", kind="B" if i < 100 else "A") for i in range(207)]
        extra = self.summary(210, "Ждем товары")
        promoted = []
        for row in [regular[201], extra]:
            order = SimpleNamespace(id=row.id, number=row.number, status=row.status,
                                    items=row.supply_items, model_dump=row.model_dump)
            promoted.append(order)
        refusal = dict(stage="sent", supplier_id=1, asked=2, refused=2, promised=0, received=0)
        histories = {r.id: {} for r in regular + [extra]}
        for order in promoted:
            histories[order.id] = {("PART", "A"): [refusal]}

        def source(connection, params):
            self.assertEqual(params["status"], "Готов к закупке")
            self.assertEqual(params["procurement"], 1)
            self.assertNotIn("contacts", params)
            self.assertEqual(params["q"], "Test")
            start = (params["page"] - 1) * params["page_size"]
            return dict(
                orders=regular[start:start + params["page_size"]], page=params["page"],
                page_size=params["page_size"], total=len(regular),
                filters=dict(statuses=["Готов к закупке"], projects=[], countries=[]),
            )

        with (
            patch.object(p, "supplier_types", return_value=p.SupplierTypes({"A"})),
            patch.object(p, "_reorder_candidates", return_value=promoted) as candidates,
            patch.object(p, "allocation_histories", return_value=histories),
            patch.object(p.onec_orders, "order_connection"),
            patch.object(p.onec_orders, "fetch_connected", side_effect=source) as ready,
        ):
            only = p.selection_orders(None, 2, q="Test", status="reorder")
            self.assertEqual([o.id for o in only.orders], [r.id for r in promoted])
            ready.assert_not_called()
            self.assertEqual(p.selection_orders(None, 1, status="reorder").total, 0)
            actual = []
            for n, count in enumerate([16] * 6 + [12, 0], start=1):
                page = p.selection_orders(None, 2, page=n, q="Test")
                self.assertEqual(page.page_size, 16)
                self.assertEqual(len(page.orders), count)
                self.assertEqual(page.total, 108)
                actual.extend(row.id for row in page.orders)
            retry = [r.id for r in promoted]
            self.assertEqual(actual, retry + [r.id for r in regular[100:] if r.id not in retry])
            candidates.assert_called_with(None, "Test")

    def test_selection_period_applies_before_counting_and_paging(self):
        start = date(2026, 1, 2)
        end = date(2026, 1, 3)
        rows = [self.summary(i) for i in range(1, 5)]
        for day, row in enumerate(rows, start=1):
            row.date = row.date.replace(day=day, hour=23 if day == 3 else 0)
        with (
            patch.object(p, "supplier_types", return_value=p.SupplierTypes({"A"})) as supplier,
            patch.object(p, "allocation_histories", side_effect=lambda _, ids: {i: {} for i in ids}),
            patch.object(p, "_reorder_candidates", return_value=[]),
            patch.object(p.onec_orders, "order_connection"),
            patch.object(p.onec_orders, "fetch_connected", return_value=dict(
                orders=rows, page=1, page_size=100, total=4,
                filters=dict(statuses=["Заказ принят"], projects=[], countries=[]),
            )) as read,
        ):
            with self.assertRaises(HTTPException) as error:
                p.selection_orders(None, 1, date_from=end, date_to=start)
            self.assertEqual(error.exception.status_code, 422)
            supplier.assert_not_called()
            result = p.selection_orders(
                None, 1, page=2, page_size=1, date_from=start, date_to=end, status="accepted_reorder"
            )
            self.assertEqual(result.total, 2)
            self.assertEqual([o.number for o in result.orders], ["3"])
            self.assertEqual(read.call_args.args[1]["date_from"], start.isoformat())
            self.assertEqual(read.call_args.args[1]["date_to"], end.isoformat())
            self.assertEqual(p.selection_orders(None, 1, date_from=start, status="accepted_reorder").total, 3)
            self.assertNotIn("date_to", read.call_args.args[1])
            self.assertEqual(p.selection_orders(None, 1, date_to=start, status="all").total, 2)
            self.assertNotIn("date_from", read.call_args.args[1])

    def test_selection_requires_one_usable_line_for_each_filter(self):
        rows = [self.summary(i, received=2 if i == 0 else 0) for i in range(10)]
        rows[1].supply_items = None
        rows[2].supply_items[0].part = ""
        rows[3].supply_items.extend(self.summary(0, kind="B").supply_items)
        rows[4].supply_items.extend(self.summary(0, kind="B").supply_items)
        # One usable item is enough, even alongside an invalid or declined one.
        rows[5].supply_items.extend(self.summary(0, kind="C").supply_items)
        rows[6].supply_items[0].qty = 0
        rows[6].supply_items.extend(self.summary(0, kind="C").supply_items)
        rows[7].supply_items[0].received_qty = 1
        rows[8].supply_items[0].kind = "B"  # match by 1C code, not displayed name
        histories = {r.id: {} for r in rows}
        sent = dict(id=19, stage="sent", supplier_id=1, asked=2, refused=0, promised=0, received=0)
        for i, allocation in [
            (3, sent), (4, dict(sent, stage="draft")), (5, dict(sent, refused=2)),
            (9, dict(sent, promised=2, received=1)),
        ]:
            histories[rows[i].id]["PART", "A"] = [allocation]
        with (
            patch.object(p, "supplier_types", return_value=p.SupplierTypes({"A", "C"})),
            patch.object(p, "_selection_batches", return_value=rows),
            patch.object(p, "allocation_histories", return_value=histories),
            patch.object(p, "_reorder_candidates", return_value=[]),
        ):
            for status in [
                "default", "Готов к закупке", "accepted_reorder", "Заказ принят", "Ждем товары", "Частично получен", "all"
            ]:
                result = p.selection_orders(None, 1, status=status)
                self.assertEqual([r.number for r in result.orders], ["5", "6", "7"])
                self.assertNotIn("supply_items", result.model_dump()["orders"][0])
            edited = p.selection_orders(None, 1, exclude=19)
            self.assertEqual([r.number for r in edited.orders], ["4", "5", "6", "7"])
            self.assertEqual(edited.orders[0].procurement.status, "Частично распределён")

    def test_all_statuses_omits_closed_and_keeps_unassigned(self):
        statuses = ["Доставлен", "Отменить", "", "Частично получен", "Заказ принят", "Упакован"]

        def source(_, params):
            status = params["status"]
            row = self.summary(1, status)
            if status == "Частично получен":
                row.date = row.date.replace(day=2)
            return dict(
                orders=[row], page=1, page_size=100, total=1,
                filters=dict(statuses=statuses, projects=[], countries=[]),
            )

        with (
            patch.object(p, "supplier_types", return_value=p.SupplierTypes({"A"})),
            patch.object(p.onec_orders, "order_connection"),
            patch.object(p.onec_orders, "fetch_connected", side_effect=source) as read,
            patch.object(p, "allocation_histories", side_effect=lambda _, ids: {i: {} for i in ids}),
        ):
            result = p.selection_orders(None, 1, status="all")
            self.assertEqual([r.status for r in result.orders], ["Частично получен", "Заказ принят", ""])
            self.assertEqual(read.call_count, 3)

    def test_selection_excludes_resolved_closed_and_deleted(self):
        def order(status, received=0):
            return p.onec_orders.Detail(
                id=uuid4(), number="INV", channel="web", date="2026-01-01T00:00:00",
                client="Buyer", client_code="TEST", project="", amount="1", country="",
                country_name="", status=status, receipt_status="ok", posted=True,
                closed=False, returns=False, tracking="track", carrier="", weight_kg=None,
                length=0, width=0, height=0, company="", payment="", shipping=0,
                discount=0, extra=0, refunded=0, comment="", client_comment="",
                recipient=dict(name="", street="", city="", region="", postal="", email="", phone=""),
                items=[dict(part="A", kind="1", kind_name="Type", description="Part",
                            price=1, amount=1, hs="", origin="", qty=2,
                            received_qty=received, weight_kg=None)],
            )
        waiting = order("Ждем товары")
        partial = order("Частично получен", 1)
        blocked = order("Готов к отправке")
        closed = order("Отправлен")
        closed.closed = True
        full = order("Ждем товары", 2)
        reserved = order("Ждем товары")
        replaced = order("Ждем товары")
        current = [waiting, partial, blocked, closed, full, reserved, replaced]
        by_id = {o.id: o for o in current}
        rejected = dict(stage="sent", supplier_id=1, asked=2, refused=2, promised=0, received=0)
        histories = {o.id: {("A", "TYPE"): [rejected]} for o in current}
        histories[reserved.id]["A", "TYPE"].append(dict(stage="draft", asked=2))
        histories[replaced.id]["A", "TYPE"].append(dict(rejected, supplier_id=2, refused=0))
        db = Mock()
        db.scalars.return_value.all.return_value = [uuid4(), *by_id]
        def read(_, invoice):
            if invoice not in by_id:
                raise HTTPException(404, "Deleted")
            return by_id[invoice]
        with (
            patch.object(p, "supplier_types", return_value=p.SupplierTypes({"1"})),
            patch.object(p, "read_order", side_effect=read),
            patch.object(p, "allocation_histories", return_value=histories),
        ):
            for q in ["", "BuY", "track", "test", "INV", "web"]:
                result = p.selection_orders(db, 2, q=q, status="reorder")
                self.assertEqual([r.id for r in result.orders], [waiting.id, partial.id])
                self.assertEqual([r.procurement.free for r in result.orders], [2, 1])
                self.assertNotIn("recipient", result.model_dump()["orders"][0])
            self.assertEqual(p.selection_orders(db, 2, q="absent", status="reorder").total, 0)
            partial.date = partial.date.replace(day=2, hour=23, minute=59, second=59)
            day = partial.date.date()
            with patch.object(p, "_selection_batches", return_value=[]):
                for status in ("default", "accepted_reorder", "reorder"):
                    result = p.selection_orders(db, 2, status=status, date_from=day, date_to=day)
                    self.assertEqual([o.id for o in result.orders], [partial.id])
                    self.assertEqual(result.total, 1)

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

    def test_coverage_across_suppliers(self):
        def item(kind, qty):
            return SimpleNamespace(
                part="X", kind=kind, kind_name=kind, qty=qty, received_qty=0,
                description="Part",
            )
        order = SimpleNamespace(
            id=uuid4(), number="INV", closed=False, returns=False, extra_received=[],
            status="Заказ принят", receipt_status="ok", items=[item("A", 2), item("B", 3)],
        )
        lines = p.invoice_lines(order)
        first = dict(stage="sent", asked=2, promised=0, refused=0, received=0, supplier_id=1)
        second = dict(first, asked=3, supplier_id=2, stage="draft")
        history = {("X", "A"): [first], ("X", "B"): []}
        self.assertEqual(p.summarize(lines, {}).status, "К закупке")
        self.assertEqual(p.summarize(lines, history).free, 3)
        self.assertEqual(p.summarize(lines, history).status, "Частично распределён")
        first["asked"] = 5
        self.assertIsNone(sync.waiting_payload(order, history))
        first["asked"] = 2
        history["X", "B"].append(second)
        self.assertEqual(p.summarize(lines, history).status, "В черновиках")
        self.assertIsNone(sync.waiting_payload(order, history))
        second["stage"] = "sent"
        payload = sync.waiting_payload(order, history)
        self.assertTrue(sync.still_covered(payload, history))
        self.assertEqual(p.summarize(lines, history).status, "Ждём товары")
        for status in ("Ждем товары", "Частично получен", "Отменить", "Готов к отправке",
                       "Доставлен", "Запросить доплату", "Ожидаем доплату", ""):
            order.status = status
            self.assertIsNone(sync.waiting_payload(order, history))
        order.status = "Заказ принят"
        second["refused"] = 1
        self.assertFalse(sync.still_covered(payload, history))
        self.assertIsNone(sync.waiting_payload(order, history))
        self.assertEqual(p.summarize(lines, history).status, "Нужна дозакупка")
        second["refused"] = 0
        order.items[0].received_qty = 1
        self.assertIsNone(sync.waiting_payload(order, history))
        self.assertEqual(p.summarize(p.invoice_lines(order), history).status, "Частично получен")
        order.items[0].received_qty, order.items[1].received_qty = 2, 3
        self.assertEqual(p.summarize(p.invoice_lines(order), history).status, "Получен")

    def test_partial_or_changed_order_cannot_enqueue_waiting(self):
        item = SimpleNamespace(part="X", kind="A", kind_name="Type", qty=3, received_qty=0)
        order = SimpleNamespace(
            id=uuid4(), number="INV", closed=False, returns=False, extra_received=[],
            status="Заказ принят", receipt_status="ok", items=[item],
        )
        history = {("X", "TYPE"): [dict(stage="sent", asked=2, refused=0)]}
        self.assertIsNone(sync.waiting_payload(order, history))
        history["X", "TYPE"].append(dict(stage="sent", asked=1, refused=0))
        self.assertIsNotNone(sync.waiting_payload(order, history))
        for changed in (
            dict(returns=True), dict(closed=True), dict(extra_received=[{}]),
            dict(receipt_status="forbidden"), dict(items=[]),
            dict(items=[item, SimpleNamespace(**(vars(item) | {"kind": "B"}))]),
        ):
            self.assertIsNone(sync.waiting_payload(SimpleNamespace(**(vars(order) | changed)), history))

    def test_waiting_http(self):
        payload = dict(id=str(uuid4()), number="INV", items=[])
        reply = dict(id=payload["id"], number="INV", procurement_waiting=True)
        client = httpx.Client
        with (
            patch.object(sync, "connection_settings", return_value=(("https://test.invalid/base", "u", "p"), None)),
            patch.object(sync.httpx, "Client") as setup,
        ):
            def respond(request):
                self.assertTrue(request.url.path.endswith("/hs/koravto/procurement-waiting"))
                self.assertEqual(request.method, "POST")
                return httpx.Response(code, json=body)
            setup.side_effect = lambda **kw: client(transport=httpx.MockTransport(respond), **kw)
            for code, body in [(409, reply), (404, {}), (200, reply | dict(id=str(uuid4()))), (200, {})]:
                self.assertTrue(sync.send_waiting(None, payload))
            code, body = 200, reply
            self.assertEqual(sync.send_waiting(None, payload), "")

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
            patch.object(p, "one", return_value={"onec_id": vendor, "details": {}}) as record,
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

    def test_promises_require_explicit_integer_quantities_without_receipts(self):
        answer = dict(id=1, promised=1, refused=0)
        for lines in (
            [], [dict(id=1, promised=1)], [dict(answer, received=0)], [dict(answer, promised=-1)],
            [dict(answer, promised=0.5)], [dict(answer, refused=True)], [dict(answer, id=0)],
        ):
            with self.subTest(lines=lines), self.assertRaises(ValidationError):
                p.Promises(version=1, lines=lines)

    @unittest.skipUnless(os.getenv("SUPPLY_TEST_DB") == "1", "isolated test database required")
    def test_promises_are_atomic_and_only_resolve_edited_orders(self):
        actor = SimpleNamespace(id=uuid4())
        invoices = sorted([uuid4() for _ in range(3)])
        item = SimpleNamespace(part="PART", kind="A", kind_name="A", qty=4, received_qty=0)

        def order(db, invoice):
            return SimpleNamespace(id=invoice, number="001", status="Заказ принят", items=[item])

        with (
            SessionLocal() as db,
            patch.object(p, "read_order", side_effect=order),
            patch.object(p, "supplier_types", return_value=p.SupplierTypes({"A"})),
            patch.object(p, "catalog"),
            patch.object(p, "waiting_payload", return_value=None),
        ):
            vendor = p.save_supplier(p.Supplier(name=str(uuid4())), db)
            draft = p.Draft(
                supplier_id=vendor["id"], owner="Test", day=date.today(), due=date.today(),
                header=dict(buyer="Test", vendor="Test", brand="A", phone="000"),
                lines=[dict(invoice=i, part="PART", kind="A", asked=4) for i in invoices],
            )
            key = p.draft(draft, db, actor)["id"]
            first, second, untouched = p.lines_for(db, key)
            decline = dict(id=second["id"], promised=0, refused=4)
            with self.assertRaises(HTTPException) as error:
                p.save_promises(key, p.Promises(version=1, lines=[decline]), db, actor)
            self.assertEqual(error.exception.status_code, 409)
            db.rollback()
            p.mark_sent(key, p.Version(version=1), db, actor, BackgroundTasks())
            p.answer(key, first["id"], p.Answer(version=2, promised=2, received=1, refused=1), db, actor)
            before = p.request_info(key, db)
            answer = dict(id=first["id"], promised=3, refused=1)
            for invalid, status in (
                (decline, 422), (dict(answer, id=untouched["id"] + 1), 409),
                (dict(answer, promised=0, refused=4), 422), (dict(answer, promised=4, refused=0), 422),
                (dict(answer, promised=2), 422), (dict(answer, promised=4), 422),
            ):
                body = p.Promises(version=3, lines=[decline, invalid])
                with self.subTest(invalid=invalid), self.assertRaises(HTTPException) as error:
                    p.save_promises(key, body, db, actor)
                self.assertEqual(error.exception.status_code, status)
                self.assertEqual(p.request_info(key, db), before)
                db.rollback()

            body = p.Promises(version=3, lines=[decline, answer])
            with patch.object(p, "invoice_lock", wraps=p.invoice_lock) as lock:
                self.assertEqual(p.save_promises(key, body, db, actor), {"id": key})
                self.assertEqual([c.args[1] for c in lock.call_args_list], invoices[:2])
            with self.assertRaises(HTTPException) as stale:
                p.save_promises(key, body, db, actor)
            self.assertEqual(stale.exception.status_code, 409)
            db.rollback()
            saved = p.request_info(key, db)
            self.assertEqual(saved["version"], 4)
            self.assertEqual(saved["lines"], [
                dict(first, promised=3, refused=1, received=1), dict(second, refused=4), untouched,
            ])
            events = p.rows(db, "SELECT actor,data FROM supply_event WHERE request_id=:key "
                             "AND action='promises'", key=key)
            self.assertEqual(events, [dict(actor=str(actor.id), data=body.model_dump())])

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
            status="Заказ принят", returns=False, extra_received=[],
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
            own = p.pick_order(invoice, db, a, key)
            self.assertEqual(own["lines"][0]["free"], 4)
            self.assertEqual(own["procurement"].status, "В черновиках")
            self.assertEqual(p.excel(key, db).body[:2], b"PK")
            doc.version = 1
            p.draft(doc, db, actor, key)
            with self.assertRaises(HTTPException):
                p.mark_sent(key, p.Version(version=1), db, actor, BackgroundTasks())
            db.rollback()
            vendors[0].product_types = [ProductType(code="2", name="B")]
            doc.version = 2
            for operation in (lambda: p.draft(doc, db, actor, key),
                              lambda: p.excel(key, db),
                              lambda: p.mark_sent(key, p.Version(version=2), db, actor, BackgroundTasks())):
                with self.assertRaises(HTTPException) as error:
                    operation()
                self.assertEqual(error.exception.status_code, 409)
                db.rollback()
                self.assertEqual(p.request_info(key, db)["version"], 2)
            vendors[0].product_types = [ProductType(code="1", name="A")]
            tasks = BackgroundTasks()
            p.mark_sent(key, p.Version(version=2), db, actor, tasks)
            def sync_state():
                return p.request_info(key, db)["status_updates"][0]["state"]
            self.assertEqual(sync_state(), "pending")
            with patch.object(sync, "send_waiting", side_effect=["Ошибка", ""]) as send:
                asyncio.run(tasks())
                self.assertEqual(sync_state(), "failed")
                retry = BackgroundTasks()
                p.retry_sync(key, p.Version(version=3), db, actor, retry)
                self.assertEqual(sync_state(), "pending")
                asyncio.run(retry())
                self.assertEqual(sync_state(), "synced")
                sync.sync_waiting(key, str(actor.id))
                self.assertEqual(send.call_count, 2)
                self.assertEqual(send.call_args.args[1]["id"], str(invoice))
                self.assertEqual(len(send.call_args.args[1]["items"]), 2)
            self.assertEqual(p.pick_order(invoice, db, a)["procurement"].status, "Ждём товары")
            vendors[0].product_types = []
            self.assertEqual(p.excel(key, db).body[:2], b"PK")
            vendors[0].product_types = [ProductType(code="1", name="A")]
            line = p.request_info(key, db)["lines"][0]
            p.answer(
                key, line["id"], p.Answer(version=3, promised=2, refused=2, received=1), db, actor
            )
            self.assertEqual(p.pick_order(invoice, db, a)["lines"][0]["free"], 2)
            self.assertEqual(p.pick_order(invoice, db, a)["procurement"].status, "Нужна дозакупка")
            # After the first supplier refuses, the invoice remains in the
            # 1C waiting state but is actionable in the default picker.
            order.status = "Ждем товары"
            order.channel = order.client_code = order.tracking = ""
            header = p.onec_orders.Summary(
                id=invoice, number="001", channel="", date="2026-01-01T00:00:00",
                client="test", client_code="", project="", amount=1, country="",
                country_name="", status=order.status,
            )
            order.model_dump = header.model_dump
            def needs_reorder(supplier=b):
                with patch.object(p, "_selection_batches", return_value=[]):
                    return any(o.id == invoice for o in p.selection_orders(db, supplier).orders)
            self.assertFalse(needs_reorder(a))
            self.assertTrue(needs_reorder(b))
            doc.lines[0].asked = 2
            with self.assertRaises(HTTPException):
                p.draft(doc, db, actor)
            db.rollback()
            doc.supplier_id = b
            other = p.draft(doc, db, actor)["id"]
            self.assertFalse(needs_reorder())
            p.cancel(other, p.Version(version=1), db, actor)
            self.assertTrue(needs_reorder())
            self.assertEqual(p.pick_order(invoice, db, a)["lines"][0]["free"], 2)
            self.assertTrue(p.suppliers(db)["items"])
