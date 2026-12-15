import json
import os
import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy import func, select

from app.core.db import SessionLocal
from app.models import AIDraft, Customer, Message, QuickReply, QuickReplyRevision, now, uid
from app.services.reply_templates import SEED, UNFILLED, render
from tests import test_bilingual_dialogs as bilingual
from tests import test_v1_completion as completion


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.items = {t["code"]: t for t in json.loads(SEED.read_text())}

    def test_seed_and_every_render(self):
        self.assertEqual(set(self.items), {f"T{i:02}" for i in range(1, 60)} - {"T28"})
        sample = dict(order_no="A1", part_no="P1", amount="100.00", tracking="TR1", date="2027-01-03",
                      ship_day="today", item="engine", dimensions="2 × 3 × 4 cm", description="test",
                      product_link="https://example.invalid/p/01", qty="1")
        for code, row in self.items.items():
            body = row["body"]
            groups = {"T24":[[sample]], "T39":[[sample],[sample]], "T40":[[sample]]}.get(code, [])
            with self.subTest(template=code):
                self.assertTrue(body.endswith("\n"))
                output = render(code, body, sample, groups)
                self.assertFalse(UNFILLED.search(output))
                for field in ("kind","when","unless","trigger"):
                    self.assertTrue(row[field])

    def test_date_repeats_and_url(self):
        body = self.items["T02"]["body"]
        for key, value, expected in (("date","2027-02-01","on 2027-02-01"),("days","3","within 3 business days")):
            out = render("T02",body,dict(order_no="1",part_no="2",**{key:value}),[])
            self.assertEqual(out,body.replace("[ORDER NUMBER]","1").replace("[PART NUMBER]","2").replace("[DATE / WITHIN X BUSINESS DAYS]",expected))
        row={"part_no":"A/B","description":"item","qty":"2"}
        body=self.items["T24"]["body"]
        line="• [PART NUMBER] — [DESCRIPTION] — [QTY] pcs\n"
        for n in (1,3):
            self.assertEqual(render("T24",body,{},[[row]*n]),body.replace(line*2,"• A/B — item — 2 pcs\n"*n))
        self.assertIn("?q=A%2FB",render("T34",self.items["T34"]["body"],row,[]))


@unittest.skipUnless(os.getenv("CRM_INTEGRATION_TEST")=="1","isolated database only")
class AdminAcceptance(unittest.TestCase):
    setUp=completion.CompletionTests.setUp
    tearDown=completion.CompletionTests.tearDown
    session=completion.CompletionTests.session

    def test_import_history_and_legacy(self):
        base="/api/reply-templates"
        self.assertEqual(self.manager_client.get(base+"/admin").status_code,403)
        self.assertEqual(len([r for r in self.client.get(base+"/admin").json() if int(r["code"][1:])<=59]),58)
        legacy=self.client.post("/api/quick-replies",json={"title":"Test legacy","body":"{имя} {номер_заказа}"}).json()
        with SessionLocal() as db:
            before=db.scalar(select(func.count()).select_from(QuickReplyRevision))
        self.assertEqual(self.client.post(base+"/import").json(),{"added":0})
        self.assertEqual(self.client.post(base+"/import").json(),{"added":0})
        with SessionLocal() as db:
            self.assertEqual(before,db.scalar(select(func.count()).select_from(QuickReplyRevision)))
            self.assertIsNone(db.get(QuickReply,legacy["id"]).template_code)
        self.assertIn(legacy,self.manager_client.get("/api/quick-replies").json())
        original=self.client.get(base+"/admin").json()[0]
        record=self.client.post(base,json={**original,"version":0,"active":False,"title":"Integration test"}).json()
        self.assertNotIn(record["code"],[r["code"] for r in self.manager_client.get(base).json()])
        path=base+"/"+record["code"]
        updated=self.client.put(path,json={**record,"title":"Updated","active":True})
        self.assertEqual(updated.status_code,200)
        self.assertEqual(self.client.put(path,json=record).status_code,409)
        self.assertEqual(self.client.post(base+"/import").json(),{"added":0})
        self.assertEqual([r["title"] for r in self.client.get(path+"/history").json()],["Updated","Integration test"])


@unittest.skipUnless(os.getenv("CRM_INTEGRATION_TEST")=="1","isolated database only")
class SendingAcceptance(unittest.TestCase):
    setUp=bilingual.BilingualAcceptance.setUp
    tearDown=bilingual.BilingualAcceptance.tearDown
    session=bilingual.BilingualAcceptance.session

    def test_three_paths_and_translation(self):
        render_path="/api/reply-templates/T02/render"
        args={"version":3,"conversation_id":self.cid,"values":{"order_no":"1"}}
        self.assertEqual(self.client.post(render_path,json=args).status_code,422)
        args["values"].update(part_no="ABC123",days="3",ship_day="tomorrow")
        response=self.client.post(render_path,json=args)
        self.assertEqual(response.status_code,200)
        self.assertIn("within 3 business days",response.json()["text"])
        self.assertEqual(response.json()["text"].count("Best regards,"),1)
        self.assertTrue(response.json()["text"].startswith("Hello!\n\nThank you"))
        with SessionLocal() as db:
            customer = db.get(Customer, self.customer)
            marker = uid()[:6]
            customer.name = marker
            customer.name_manual = True
            db.commit()
        self.assertTrue(self.client.post(render_path,json=args).json()["text"].startswith(f"Hello {marker}!\n\nThank you"))
        with SessionLocal() as db:
            draft=db.get(AIDraft,self.did)
            draft.body="Test [PRICE]"
            draft.language="en"
            draft.manager_versions={}
            db.commit()
        target=f"/api/conversations/{self.cid}/messages"
        payload={"client_id":uid(),"source_language":"en","target_language":"original"}
        with patch("app.services.outbox.WazzupAdapter.send_message",new_callable=AsyncMock) as transport:
            for marker in ("[PART NUMBER]","{part_no}","{номер_заказа}"):
                self.assertEqual(self.client.post(target,json={**payload,"text":marker}).status_code,422)
            self.assertEqual(self.client.post(f"/api/drafts/{self.did}/send",json={"source_language":"en","target_language":"original"}).status_code,422)
            with patch("app.api.inbox.translate_before_send",new=AsyncMock(return_value="[PRICE]")):
                self.assertEqual(self.client.post(target,json={**payload,"text":"Test","target_language":"ru"}).status_code,422)
            with SessionLocal() as db:
                self.assertFalse(db.scalar(select(Message.id).where(Message.conversation_id==self.cid,Message.direction=="out")))
                self.assertEqual(db.get(AIDraft,self.did).decision,"pending")
            self.assertEqual(self.client.post(target,json={**payload,"text":response.json()["text"]}).status_code,201)
            transport.assert_not_called()

    def test_auto_stops_before_enqueue_for_each_text(self):
        from app.services.ai import queue_auto

        for source, target in (("[PRICE]", "valid"), ("valid", "{part_no}")):
            with self.subTest(source_has_marker=source.startswith("[")):
                with SessionLocal() as db:
                    draft = db.get(AIDraft, self.did)
                    draft.state, draft.auto_at, draft.body = "ready", now(), target
                    draft.manager_versions = {draft.manager_language: source}
                    db.commit()
                with patch("app.services.ai.auto_allowed", return_value=True):
                    queue_auto()
                with SessionLocal() as db:
                    draft = db.get(AIDraft, self.did)
                    self.assertIsNone(draft.message_id)
                    self.assertIsNone(draft.auto_at)
                    self.assertEqual(draft.decision, "pending")
                    self.assertEqual(draft.reason, "unfilled_template")
                    self.assertIsNone(db.scalar(select(Message.id).where(
                        Message.conversation_id == self.cid, Message.direction == "out")))
