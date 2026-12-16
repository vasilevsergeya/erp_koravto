import os
import unittest
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import select

from app.api.inbox import MessageInput, enqueue
from app.core.db import SessionLocal
from app.integrations.mail_delivery import reply_message, rfc_message_id
from app.integrations.mail_import import imap_batch
from app.models import (
    AIDraft,
    AuditEvent,
    Conversation,
    Customer,
    CustomerIdentity,
    MailSync,
    Message,
    User,
    now,
    uid,
)
from app.services.customers import structure_lock
from app.services.mail_dialogs import channel_for, channel_links, contact_dialog, import_letter
from app.services.outbox import deliver_message
from tests.synthetic_mail import mailbox_id, message_ref


class MailReplyTests(unittest.TestCase):
    def test_mime_reply_has_one_recipient_and_one_attachment(self):
        root, parent = message_ref(), message_ref()
        letter = reply_message(mailbox_id(), mailbox_id(), message_ref(),
                               {"subject": "Re: Order", "rfc_id": parent, "references": root},
                               "Текст ответа", ("прайс.pdf", "application/pdf", b"synthetic"))
        self.assertEqual(letter["Subject"], "Re: Order")
        self.assertEqual(letter["References"], f"{root} {parent}")
        self.assertEqual(letter["In-Reply-To"], parent)
        self.assertIsNone(letter["Cc"])
        self.assertEqual(letter.get_body().get_content().strip(), "Текст ответа")
        self.assertEqual(next(letter.iter_attachments()).get_filename(), "прайс.pdf")

    def test_sync_picks_up_new_mail_after_initial_scan(self):
        client = MagicMock()
        client.search.return_value = []
        info = {b"UIDVALIDITY": 1, b"UIDNEXT": 551}
        _, state = imap_batch(client, info, mailbox_id(), {}, True)
        self.assertEqual((state["high"], state["older"]), (550, 294))
        _, new = imap_batch(client, {**info, b"UIDNEXT": 558}, "", state, True)
        self.assertEqual(new["high"], 557)
        self.assertIn("551:557", client.search.call_args.args[0])


@unittest.skipUnless(os.getenv("CRM_INTEGRATION_TEST") == "1", "Needs isolated Postgres and Redis")
class MailWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def test_direct_gmail_reply_and_later_inbound(self):
        mailbox, buyer = mailbox_id(), mailbox_id()
        channel = channel_for(mailbox)
        letter = dict(contacts=[{"email": buyer}], text="Mail", unread=True)
        start = 1_794_840_000_000
        with SessionLocal() as db:
            def receive(ident, seconds, sent=False, live=True):
                import_letter(db, channel, mailbox, dict(letter, provider_id=ident, outgoing=sent,
                              at=start + seconds * 1000), live)

            from app.services.ai import enqueue_draft, latest_inbound
            receive("a0", 0)
            receive("a2", 2)
            dialog = db.scalars(select(Conversation).where(Conversation.chat_id == buyer)).one()
            self.assertIsNone(db.scalar(select(AIDraft).where(AIDraft.conversation_id == dialog.id)))
            enqueue_draft(db, latest_inbound(db, dialog.id), manual=True)
            draft = db.scalars(select(AIDraft).where(
                AIDraft.conversation_id == dialog.id, AIDraft.decision == "pending")).one()
            receive("a1", 1, sent=True)  # Delayed Sent copy, followed by a newer question.
            self.assertEqual((dialog.unread_count, draft.decision), (2, "pending"))
            # A local send still in the queue is not part of the delivered correspondence.
            db.add(Message(conversation_id=dialog.id, channel_id=channel, external_id=uid(),
                           direction="out", author_type="user", status="queued"))
            receive("a4", 2, sent=True, live=False)
            self.assertEqual((dialog.unread_count, dialog.state, dialog.answered_seq),
                             (0, "waiting_customer", 2))
            self.assertEqual(draft.decision, "superseded")
            receive("a3", 2)  # Same IMAP second, earlier Gmail message.
            self.assertEqual(dialog.unread_count, 0)
            receive("a5", 2)
            receive("a4", 2, sent=True)
            self.assertEqual((dialog.unread_count, dialog.state), (1, "waiting_us"))

    async def test_delayed_gmail_reply_preserves_manual_flag(self):
        from app.services.mail_dialogs import clear_gmail_reply_flag

        channel, buyer = uid(), mailbox_id()
        letter = dict(contacts=[{"email": buyer}], text="Mail", at=1_794_840_000_000, unread=True)
        with SessionLocal() as db:
            import_letter(db, channel, "", dict(letter, provider_id="a1", outgoing=False), True)
            dialog = db.scalars(select(Conversation).where(Conversation.chat_id == buyer)).one()
            db.add(AuditEvent(target=dialog.id, action="conversation.requires_reply", created_at=now()))
            import_letter(db, channel, "", dict(letter, at=letter["at"] + 1000,
                          provider_id="a2", outgoing=True), True)
            self.assertFalse(clear_gmail_reply_flag(db, dialog))
            self.assertEqual((dialog.unread_count, dialog.state), (1, "waiting_us"))

    async def test_exact_onec_email_links_separate_cards_in_both_directions(self):
        channel, fingerprint = uid(), uid()
        mock_id = str(len(fingerprint))
        buyer = mailbox_id()
        account = {"email": mailbox_id(), "emails": [" " + buyer.upper() + " "],
                   "phones": []}
        with (SessionLocal() as db,
              patch("app.services.mail_dialogs.connected_channel", return_value=channel)):
            mail = contact_dialog(db, channel, {"email": buyer}, now())
            other_box = contact_dialog(db, uid(), {"email": buyer}, now())
            card = Customer()
            db.add(card)
            db.flush()
            wa = Conversation(customer_id=card.id, channel_id=uid(), chat_id=uid(),
                              chat_type="whatsapp", phone="test-" + mock_id,
                              onec_phone=mock_id, onec_config=fingerprint,
                              onec_checked_at=now(), onec_clients=[account])
            db.add(wa)
            db.flush()
            self.assertEqual(channel_links(db, [mail], fingerprint), {})
            db.add(Message(conversation_id=wa.id, channel_id=wa.channel_id, external_id=uid(),
                           direction="in", author_type="customer"))
            db.flush()
            for source, target in [(mail, wa), (wa, mail)]:
                links = channel_links(db, [source], fingerprint)
                self.assertEqual([link["id"] for link in links[source.id]], [target.id])
            self.assertEqual(channel_links(db, [other_box], fingerprint), {})
            self.assertEqual(channel_links(db, [wa], uid()), {})
            wa.onec_clients = [account, {"email": buyer}]
            db.flush()
            self.assertEqual(channel_links(db, [mail], fingerprint), {})
            wa.onec_clients = [{"email": buyer.upper()}]
            wa.onec_phone = str(len(fingerprint) + 1)
            db.flush()
            self.assertEqual(channel_links(db, [mail], fingerprint), {})
            wa.onec_phone = mock_id
            db.flush()
            self.assertEqual(channel_links(db, [mail], fingerprint)[mail.id][0]["id"], wa.id)
            db.get(CustomerIdentity, mail.customer_identity_id).verified = True
            db.flush()
            self.assertEqual(channel_links(db, [wa], fingerprint), {})

    async def test_first_page_commits_checkpoint_with_first_message(self):
        from app.services.mail_dialogs import sync_page

        box, buyer = mailbox_id(), mailbox_id()
        gmail = AsyncMock()
        gmail.address.return_value = box

        @asynccontextmanager
        async def mailbox(_):
            yield gmail

        letter = dict(contacts=[{"email": buyer}], provider_id="first", at=1_710_000_000_000,
                      text="First letter", outgoing=False, unread=False)
        with (patch("app.api.mail.mailbox", mailbox),
              patch("app.services.mail_dialogs.direct_secret", return_value="synthetic"),
              patch("app.integrations.mail_import.read_page", new_callable=AsyncMock,
                    return_value=([letter], {"older": 3}))):
            self.assertTrue(await sync_page(True))
        with SessionLocal() as db:
            sync = db.get(MailSync, channel_for(box))
            self.assertEqual(sync.checkpoint["older"], 3)
            self.assertIsNotNone(db.scalar(select(Message.id).where(Message.channel_id == sync.channel_id)))

    async def test_import_reply_idempotency_and_sent_echo(self):
        buyer, mailbox = mailbox_id(), mailbox_id()
        channel, token = channel_for(mailbox), uid()
        parent_ref = message_ref()
        letter = dict(contacts=[{"email": buyer}], provider_id="a1", at=1_794_840_000_000,
                      subject="Order", rfc_id=parent_ref, thread_id="abcd", text="Question",
                      unread=True, outgoing=False, attachments=[], sender={"email": buyer}, recipients=[])
        with SessionLocal() as db:
            structure_lock(db)
            import_letter(db, channel, mailbox, letter, False)
            import_letter(db, channel, mailbox, letter, False)
            dialog = db.scalar(select(Conversation).where(Conversation.chat_id == buyer))
            self.assertEqual(dialog.unread_count, 1)
            received = db.scalar(select(Message).where(Message.conversation_id == dialog.id))
            user = User(email=mailbox_id(), password_hash=uid(), role="admin")
            db.add(user)
            db.flush()
            wa = Conversation(chat_type="whatsapp", customer_id=dialog.customer_id, channel_id="test",
                              chat_id=uid())
            db.add(wa)
            db.flush()
            db.add(Message(conversation_id=wa.id, channel_id="test", external_id=uid(), direction="in", author_type="client"))
            db.flush()
            with patch("app.services.mail_dialogs.connected_channel", return_value=channel):
                links = channel_links(db, [wa, dialog], "0")
                self.assertEqual(links[dialog.id][0]["id"], wa.id)
                self.assertEqual(links[wa.id][0]["id"], dialog.id)
            body = MessageInput(client_id=token, text="Reply", quoted_message_id=received.id)
            self.assertEqual(enqueue(db, dialog, body, user).id, enqueue(db, dialog, body, user).id)
            db.commit()
            dialog_id = dialog.id
        ctx = {"redis": AsyncMock()}
        with patch("app.services.mail_dialogs.deliver_mail", new_callable=AsyncMock,
                   return_value={"messageId": "submitted:" + token}) as submit, patch("app.services.outbox.asyncio.sleep", new_callable=AsyncMock):
            await deliver_message(ctx, token)
            await deliver_message(ctx, token)
            submit.assert_awaited_once()
            self.assertEqual(submit.call_args.args[4]["rfc_id"], parent_ref)
        with SessionLocal() as db:
            structure_lock(db)
            import_letter(db, channel, mailbox, {**letter, "provider_id": "a2", "outgoing": True,
                          "rfc_id": rfc_message_id(token), "text": "Reply", "at": letter["at"] + 1000}, True)
            db.commit()
            all_messages = db.scalars(select(Message).where(Message.conversation_id == dialog_id)).all()
            self.assertEqual(len(all_messages), 2)
            self.assertEqual(db.get(Message, token).status, "sent")
            self.assertEqual(db.get(Conversation, dialog_id).unread_count, 0)


@unittest.skipUnless(os.getenv("CRM_INTEGRATION_TEST") == "1", "Needs isolated Postgres")
class EmployeeTransferTests(unittest.TestCase):
    def test_requires_replacement_and_preserves_closed_work_on_restore(self):
        from fastapi import HTTPException

        from app.api.team_admin import Access, access, assignments
        from app.models import Board, Task, TaskType, now

        with SessionLocal() as db:
            admin, leaving, target = [
                User(email=mailbox_id(), role=role, password_hash=uid())
                for role in ("admin", "manager", "manager")
            ]
            board, kind = Board(name=uid(), position=0, statuses=[]), TaskType(name=uid())
            db.add_all([admin, leaving, target, board, kind])
            db.flush()
            dialogs = [Conversation(channel_id=uid(), chat_id=uid(), assignee_id=leaving.id, state=state)
                       for state in ("waiting_us","closed")]
            tasks = [Task(client_id=uid(), title="Demo", board_id=board.id, status_id=uid(),
                          type_id=kind.id, author_id=admin.id, assignee_id=leaving.id, completed_at=done)
                     for done in (None, now())]
            db.add_all([*dialogs, *tasks])
            db.commit()
            self.assertEqual(assignments(leaving.id, admin, db), {"dialogs": 1, "tasks": 1})
            body = Access(active=False, role=leaving.role, version=leaving.access_version)
            with self.assertRaises(HTTPException):
                access(leaving.id, body, admin, db)
            db.rollback()
            self.assertTrue(leaving.active)
            with self.assertRaises(HTTPException):
                access(leaving.id, body.model_copy(update={"transfer_to":leaving.id}), admin, db)
            db.rollback()
            result = access(leaving.id, body.model_copy(update={"transfer_to":target.id}), admin, db)
            self.assertFalse(result["active"])
            for collection in [tasks, dialogs]:
                self.assertEqual([obj.assignee_id for obj in collection],[target.id, leaving.id])
            result = access(leaving.id, Access(active=True,role=leaving.role,version=result["access_version"]),admin,db)
            self.assertTrue(result["active"])
            self.assertEqual(tasks[0].assignee_id,target.id)
