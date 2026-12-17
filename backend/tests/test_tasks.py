"""Task acceptance in selftest's disposable Postgres; no external deliveries."""

import os
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.api.auth import COOKIE
from app.core.config import config
from app.core.db import SessionLocal
from app.core.security import hash_password, token_hash
from app.core.settings import invalidate_settings, put_setting
from app.main import app
from app.models import (
    Attachment,
    Board,
    Conversation,
    LoginSession,
    Message,
    Notification,
    Task,
    TaskHistory,
    TaskType,
    User,
    now,
    uid,
)
from app.services.tasks import overdue_reminders


@unittest.skipUnless(os.getenv("CRM_INTEGRATION_TEST") == "1", "Requires isolated Postgres")
class TasksAcceptance(unittest.TestCase):
    def setUp(self):
        self.admin, self.staff, self.other = uid(), uid(), uid()
        self.conversation, self.board, self.kind = uid(), uid(), uid()
        self.statuses = [
            {"id": uid(), "name": name, "color": "blue", "position": i, "terminal": i >= 2}
            for i, name in enumerate(["Новая", "В работе", "Готово", "Отменено"])
        ]
        with SessionLocal() as db:
            for user_id, role in [
                (self.admin, "admin"),
                (self.staff, "staff"),
                (self.other, "manager"),
            ]:
                db.add(
                    User(
                        id=user_id,
                        email=user_id + "@example.invalid",
                        password_hash=hash_password(uid()),
                        role=role,
                        must_change_password=False,
                    )
                )
            db.flush()
            db.add_all(
                [
                    Board(id=self.board, name=uid(), position=100, statuses=self.statuses),
                    TaskType(id=self.kind, name=uid()),
                    Conversation(
                        id=self.conversation,
                        channel_id=uid(),
                        chat_id=uid(),
                        name="Task test customer",
                    ),
                ]
            )
            db.commit()
        self.client = self.session(self.admin)
        self.staff_client = self.session(self.staff)
        self.tmp = tempfile.TemporaryDirectory()
        self.files = patch("app.services.storage.LOCAL_ROOT", Path(self.tmp.name))
        self.files.start()

    def tearDown(self):
        self.client.close()
        self.staff_client.close()
        self.files.stop()
        self.tmp.cleanup()

    def session(self, user_id):
        raw, csrf = uid(), uid()
        with SessionLocal() as db:
            db.add(
                LoginSession(
                    token_hash=token_hash(raw),
                    user_id=user_id,
                    csrf_token=csrf,
                    expires_at=now() + timedelta(hours=1),
                )
            )
            db.commit()
        client = TestClient(
            app,
            base_url=config().public_url,
            headers={"Origin": config().public_url, "X-CSRF-Token": csrf},
        )
        client.cookies.set(COOKIE, raw)
        return client

    def create(self, client=None, **changes):
        body = {
            "client_id": uid(),
            "board_id": self.board,
            "type_id": self.kind,
            "title": "Buy parts 😀",
            "assignee_id": self.staff,
            **changes,
        }
        response = (client or self.client).post("/api/tasks", json=body)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json(), body

    def change(self, task, **changes):
        response = self.client.patch(
            "/api/tasks/" + task["id"], json={"version": task["version"], **changes}
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_task_filters_follow_the_user_across_sessions(self):
        path = f"/api/users/{self.staff}/task-filters"
        other_path = f"/api/users/{self.admin}/task-filters"
        default = {"view": "all"}
        chosen = {"view": "mine", "board_id": self.board, "sort": "due", "q": "1001"}
        self.assertEqual(self.staff_client.get(path).json(), default)
        self.assertEqual(self.staff_client.put(path, json=chosen).json(), chosen)
        with self.session(self.staff) as second_session:
            self.assertEqual(second_session.get(path).json(), chosen)
        self.assertEqual(self.client.get(other_path).json(), default)
        self.assertEqual(self.client.get(path).status_code, 403)
        self.assertEqual(self.client.put(path, json=default).status_code, 403)
        self.assertEqual(self.staff_client.get(path).json(), chosen)
        self.assertEqual(self.staff_client.put(path, json=default).json(), default)
        self.assertEqual(self.staff_client.get(path).json(), default)

    def test_menu_counts_only_assigned_unfinished_tasks(self):
        def count(client):
            return client.get("/api/conversations/counts").json()["open_tasks"]

        self.create(assignee_id=self.other, watchers=[self.staff])
        self.create(assignee_id=None)
        task, _ = self.create()
        self.assertEqual((count(self.client), count(self.staff_client)), (0, 1))
        task = self.change(task, assignee_id=self.admin)
        self.assertEqual((count(self.client), count(self.staff_client)), (1, 0))
        for terminal in self.statuses[2:]:
            task = self.change(task, status_id=terminal["id"])
            self.assertEqual(count(self.client), 0)
            task = self.change(task, status_id=self.statuses[0]["id"])
            self.assertEqual(count(self.client), 1)

    def test_rename_preserves_personal_work_with_identical_employee_names(self):
        client = self.staff_client
        task, _ = self.create(client=client, watchers=[self.other])
        self.create(assignee_id=self.other)
        self.create(status_id=self.statuses[3]["id"])
        path = "/api/tasks/" + task["id"]
        client.post(path + "/comments", json={"text": "Checking", "mentions": [self.other]})
        for actor in (self.client, client):
            self.assertEqual(
                actor.put("/api/auth/profile", json={"display_name": "Алексей"}).status_code, 200
            )
        for member_id, actor in ((self.staff, client), (self.admin, self.client)):
            self.assertEqual(actor.get("/api/auth/me").json()["id"], member_id)
        team = client.get("/api/team").json()
        twins = [m for m in team if m["name"] == "Алексей" and m["id"] in (self.staff, self.admin)]
        self.assertEqual(len({m["label"] for m in twins}), 2)
        for actor, expected in ((client, [task["id"]]), (self.client, [])):
            self.assertEqual(actor.get("/api/conversations/counts").json()["open_tasks"], len(expected))
            mine = actor.get("/api/tasks", params={"view": "mine"}).json()["items"]
            self.assertEqual([t["id"] for t in mine], expected)
        detail = client.get(path).json()
        self.assertEqual(detail["assignee_id"], self.staff)
        self.assertEqual(detail["author_id"], self.staff)
        self.assertEqual(detail["assignee_name"], "Алексей")
        self.assertEqual(detail["watchers"], [self.other])
        self.assertEqual(detail["comments"][0]["author_name"], "Алексей")
        self.assertEqual(detail["comments"][0]["mentions"], [self.other])
        params = {"board_id": self.board, "start": (now() - timedelta(days=1)).isoformat(),
                  "end": (now() + timedelta(days=1)).isoformat()}
        rows = client.get("/api/reports/assignments", params=params).json()["rows"]
        row = next(r for r in rows if r["author_id"] == r["assignee_id"] == self.staff)
        self.assertEqual((row["open"], row["assignee_name"]), (1, "Алексей"))

    def test_only_admins_can_change_board_structure(self):
        board = "/api/boards/" + self.board
        status = board + "/statuses/" + self.statuses[0]["id"]
        with self.session(self.other) as manager:
            for client in (manager, self.staff_client):
                for method, path, body in [
                    ("POST", "/api/boards", {"name": "Test board"}),
                    ("PUT", board, {"name": "Renamed board"}),
                    ("POST", board + "/statuses", {"name": "New column"}),
                    ("PUT", status, {"name": "Renamed column"}),
                    ("DELETE", status + "?move_to=" + self.statuses[1]["id"], None),
                ]:
                    with self.subTest(method=method, path=path):
                        self.assertEqual(client.request(method, path, json=body).status_code, 403)

    def test_edit_board_and_column_preserves_existing_cards(self):
        task, _ = self.create()
        board = "/api/boards/" + self.board
        name = uid()
        self.assertEqual(self.client.put(board, json={"name": name, "position": 3}).status_code, 200)
        old_id = self.statuses[0]["id"]
        added = self.client.post(board + "/statuses", json={"name": "Проверка", "position": 0})
        self.assertEqual(added.status_code, 201, added.text)
        self.assertEqual(added.json()["statuses"][0]["name"], "Проверка")
        updated = self.client.put(board + "/statuses/" + old_id,
                                  json={"name": "Входящие", "position": 0, "color": "teal"})
        self.assertEqual(updated.status_code, 200, updated.text)
        statuses = updated.json()["statuses"]
        self.assertEqual([s["position"] for s in statuses], list(range(len(statuses))))
        self.assertEqual(statuses[0]["id"], old_id)
        detail = self.client.get("/api/tasks/" + task["id"]).json()
        self.assertEqual((detail["board_name"], detail["status"]["name"]), (name, "Входящие"))
        self.assertIsNone(detail["completed_at"])

    def test_create_from_chat_retry_notification_and_completion_are_internal(self):
        before = self.staff_client.get("/api/conversations/counts").json()["open_tasks"]
        task, body = self.create(
            conversation_id=self.conversation, order_no="000012", watchers=[self.other]
        )
        self.assertEqual(
            self.staff_client.get("/api/conversations/counts").json()["open_tasks"], before + 1
        )
        duplicate = self.client.post("/api/tasks", json=body)
        self.assertEqual(duplicate.status_code, 201)
        self.assertEqual(duplicate.json()["id"], task["id"])
        with SessionLocal() as db:
            self.assertEqual(
                db.scalar(
                    select(func.count())
                    .select_from(Task)
                    .where(Task.client_id == body["client_id"])
                ),
                1,
            )
            messages = db.scalars(
                select(Message).where(Message.conversation_id == self.conversation)
            ).all()
            self.assertEqual(len(messages), 1)
            self.assertTrue(messages[0].is_private_note)
            self.assertEqual(messages[0].status, "internal")
            self.assertTrue(db.get(Conversation, self.conversation).task_updated)
        notices = self.staff_client.get("/api/notifications").json()
        self.assertEqual(notices["unread"], 1)
        self.assertEqual(notices["items"][0]["payload"]["number"], task["number"])
        done = self.staff_client.patch(
            "/api/tasks/" + task["id"],
            json={
                "version": task["version"],
                "status_id": self.statuses[2]["id"],
                "completion_comment": "Получено на склад",
            },
        )
        self.assertEqual(done.status_code, 200, done.text)
        self.assertIsNotNone(done.json()["completed_at"])
        self.assertEqual(
            self.staff_client.get("/api/conversations/counts").json()["open_tasks"], before
        )
        detail = self.client.get("/api/tasks/" + task["code"]).json()
        self.assertEqual(detail["comments"][0]["text"], "Получено на склад")
        self.assertEqual(len(detail["history"]), 2)
        with SessionLocal() as db:
            messages = db.scalars(
                select(Message).where(Message.conversation_id == self.conversation)
            ).all()
            self.assertEqual(len(messages), 2)
            self.assertTrue(all(m.task_id == task["id"] for m in messages))
            self.assertIn("Исполнитель:", messages[0].body)
            self.assertTrue(
                all(m.status == "internal" and m.direction == "system" for m in messages)
            )
        self.client.post("/api/conversations/" + self.conversation + "/read")
        self.assertFalse(
            self.client.get("/api/conversations/" + self.conversation).json()["task_updated"]
        )
        reopened = self.change(done.json(), status_id=self.statuses[1]["id"])
        self.assertIsNone(reopened["completed_at"])

    def test_concurrent_edits_and_immutable_author(self):
        task, _ = self.create()
        changed = self.change(task, title="Updated")
        self.assertEqual(changed["version"], 2)
        stale = self.client.patch(
            "/api/tasks/" + task["id"], json={"version": 1, "title": "Lost update"}
        )
        self.assertEqual(stale.status_code, 409)
        forbidden = self.client.patch(
            "/api/tasks/" + task["id"], json={"version": 2, "author_id": self.staff}
        )
        self.assertEqual(forbidden.status_code, 422)
        self.assertEqual(self.client.get("/api/tasks/" + task["id"]).json()["title"], "Updated")

    def test_status_removal_moves_tasks_and_preserves_history(self):
        task, _ = self.create()
        path = f"/api/boards/{self.board}/statuses/{self.statuses[0]['id']}"
        self.assertEqual(self.client.delete(path).status_code, 422)
        self.assertEqual(
            self.staff_client.delete(path, params={"move_to": self.statuses[2]["id"]}).status_code,
            403,
        )
        moved = self.client.delete(path, params={"move_to": self.statuses[2]["id"]})
        self.assertEqual(moved.status_code, 200, moved.text)
        task = self.client.get("/api/tasks/" + task["id"]).json()
        self.assertEqual(task["status_id"], self.statuses[2]["id"])
        self.assertIsNotNone(task["completed_at"])
        self.assertEqual(len(task["history"]), 2)

    def test_board_status_types_and_active_member_validation(self):
        self.assertEqual(
            self.staff_client.post("/api/boards", json={"name": "Forbidden"}).status_code, 403
        )
        created = self.client.post("/api/boards", json={"name": uid()})
        self.assertEqual(created.status_code, 201)
        new_board = created.json()
        task, _ = self.create()
        bad = self.client.patch(
            "/api/tasks/" + task["id"],
            json={"version": 1, "status_id": new_board["statuses"][0]["id"]},
        )
        self.assertEqual(bad.status_code, 400)
        for values in [
            {"board_id": None},
            {"priority": "wrong"},
            {"due_at": "2027-01-01T09:00:00"},
            {"labels": [" "]},
        ]:
            response = self.client.patch("/api/tasks/" + task["id"], json={"version": 1, **values})
            self.assertEqual(response.status_code, 422, response.text)
        with SessionLocal() as db:
            db.get(User, self.other).active = False
            db.commit()
        self.assertEqual(
            self.client.patch(
                "/api/tasks/" + task["id"], json={"version": 1, "assignee_id": self.other}
            ).status_code,
            400,
        )
        task = self.change(task, board_id=new_board["id"])
        self.assertEqual(task["status_id"], new_board["statuses"][0]["id"])
        self.assertEqual(
            self.client.post(
                "/api/boards/" + new_board["id"] + "/statuses",
                json={"name": "Awaiting", "position": 2},
            ).status_code,
            201,
        )

    def test_search_by_task_number_fragment(self):
        task, _ = self.create()
        digits = str(task["number"])
        queries = [
            digits, digits[:2], digits[1:-1], digits[-2:],
            task["code"], "t-" + digits[1:-1], "T-0" + digits, f" {digits} ",
        ]
        for q in queries:
            with self.subTest(q=q):
                response = self.client.get("/api/tasks", params={"q": q, "board_id": self.board})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual([row["id"] for row in response.json()["items"]], [task["id"]])
        missing = self.client.get("/api/tasks", params={"q": "9" * 20, "board_id": self.board})
        self.assertEqual(missing.json()["total"], 0)

    def test_filters_report_scope_and_csv_formula_protection(self):
        task, _ = self.create(
            title="=HYPERLINK(test)",
            due_at=(now() - timedelta(days=1)).isoformat(),
            labels=["urgent"],
            order_no="000123",
        )
        self.create(assignee_id=self.other)
        own, _ = self.create(client=self.staff_client, assignee_id=self.admin)
        interval = {
            "start": (now() - timedelta(days=1)).isoformat(),
            "end": (now() + timedelta(days=1)).isoformat(),
            "board_id": self.board,
        }
        report = self.staff_client.get("/api/reports/assignments", params=interval)
        self.assertEqual(report.status_code, 200, report.text)
        rows = report.json()["rows"]
        self.assertEqual(sum(r["total"] for r in rows), 2)
        self.assertEqual(sum(r["overdue"] for r in rows), 1)
        admin_report = self.client.get("/api/reports/assignments", params=interval).json()
        self.assertEqual(sum(r["total"] for r in admin_report["rows"]), 3)
        found = self.client.get(
            "/api/tasks", params={"q": "000123", "view": "overdue", "label": "urgent"}
        ).json()
        self.assertEqual([t["id"] for t in found["items"]], [task["id"]])
        data = self.client.get("/api/tasks/export", params={"board_id": self.board}).text
        self.assertIn("'=HYPERLINK(test)", data)
        self.assertIn("000123", data)
        self.change(own, status_id=self.statuses[2]["id"])
        rows = self.staff_client.get("/api/reports/assignments", params=interval).json()["rows"]
        self.assertEqual(sum(r["completed"] for r in rows), 1)
        self.assertTrue(any(r["hours"] is not None for r in rows))

    def test_staff_upload_and_file_ownership(self):
        file = self.staff_client.post(
            "/api/task-uploads", files={"file": ("proof.txt", b"Acceptance proof", "text/plain")}
        )
        self.assertEqual(file.status_code, 201)
        task, _ = self.create(client=self.staff_client, attachment_ids=[file.json()["id"]])
        detail = self.staff_client.get("/api/tasks/" + task["id"]).json()
        self.assertEqual(
            self.staff_client.get(detail["attachments"][0]["url"]).content, b"Acceptance proof"
        )
        forbidden = self.client.post(
            "/api/tasks",
            json={
                "client_id": uid(),
                "title": "Bad upload",
                "board_id": self.board,
                "type_id": self.kind,
                "attachment_ids": [file.json()["id"]],
            },
        )
        self.assertEqual(forbidden.status_code, 400)
        with SessionLocal() as db:
            self.assertEqual(db.get(Attachment, file.json()["id"]).uploaded_by, self.staff)

    def test_description_images_reactions_and_order_picker(self):
        image = self.client.post("/api/task-uploads", files={"file": ("sample.png", b"fixture")})
        self.assertEqual(image.status_code, 201)
        file_id = image.json()["id"]
        doc = {"type": "doc", "content": [
            {"type": "heading", "attrs": {"level": 2}, "content": [
                {"type": "text", "text": "Caption", "marks": [
                    {"type": "bold"}, {"type": "underline"},
                    {"type": "textStyle", "attrs": {"color": "#aabbcc"}}
                ]}
            ]},
            {"type": "taskImage", "attrs": {"fileId": file_id}},
            {"type": "paragraph", "content": [{"type": "text", "text": "Below"}]},
        ]}
        key = uid()[:10]
        task, _ = self.create(order_no=key, description="Caption\nBelow",
                              description_doc=doc, attachment_ids=[file_id])
        path = "/api/tasks/" + task["code"]
        numbers = self.staff_client.get("/api/task-order-numbers", params={"q": key[2:]})
        self.assertEqual(numbers.status_code, 200, numbers.text)
        self.assertIn({"number": key}, numbers.json())
        self.assertNotIn("part_no", task)
        self.assertNotIn("quantity", task)
        for client, emoji in ((self.staff_client, "👍"), (self.client, "🔥"), (self.client, "✅")):
            self.assertEqual(client.put(path + "/reaction", json={"emoji": emoji}).status_code, 200)
        detail = self.client.get(path).json()
        self.assertEqual(detail["description_doc"], doc)
        self.assertEqual(detail["version"], 1)
        self.assertEqual({r["emoji"] for r in detail["description_reactions"]}, {"👍", "✅"})
        self.assertEqual(self.staff_client.put(path + "/reaction", json={"emoji": None}).status_code, 200)
        self.assertEqual(self.client.put(path + "/reaction", json={"emoji": "?"}).status_code, 422)
        self.assertEqual(len(self.client.get(path).json()["description_reactions"]), 1)
        for fields in [
            {"attachment_ids": []},
            {"attachment_ids": [file_id] * 21},
            {"description_doc": {"type": "doc", "content": [{"type": "iframe"}]}},
            {"description_doc": {"type": "doc", "content": [
                {"type": "taskImage", "attrs": {"fileId": uid()}}
            ]}},
        ]:
            response = self.client.patch(path, json={"version": 1, **fields})
            self.assertEqual(response.status_code, 422, response.text)
        self.change(task, watchers=[self.other], assignee_id=self.other, status_id=self.statuses[1]["id"])
        self.assertEqual(self.client.get(path).json()["description_doc"], doc)

    def test_completion_note_after_status_autosave_is_not_duplicated(self):
        task, _ = self.create()
        task = self.change(task, status_id=self.statuses[2]["id"])
        self.change(task, completion_comment="Done")
        path = "/api/tasks/" + task["code"]
        duplicate = {"version": task["version"], "completion_comment": "Done"}
        self.assertEqual(self.client.patch(path, json=duplicate).status_code, 409)
        self.assertEqual([x["text"] for x in self.client.get(path).json()["comments"]], ["Done"])

    def test_twenty_arbitrary_attachments(self):
        files = []
        for i in range(20):
            response = self.client.post("/api/task-uploads", files={"file": (f"x{i}.unknown", b"data")})
            self.assertEqual(response.status_code, 201)
            files.append(response.json()["id"])
        task, _ = self.create(attachment_ids=files)
        self.assertEqual(task["attachment_ids"], files)
        self.assertEqual(len(self.client.get("/api/tasks/" + task["code"]).json()["attachments"]), 20)

    def test_thread_ownership_reply_notification_and_deletion(self):
        task, _ = self.create()
        other, _ = self.create()
        path = "/api/tasks/" + task["code"]
        url = path + "/comments"
        with self.session(self.other) as manager:
            parent = manager.post(url, json={"text": "Question"}).json()["id"]
            edit = {"text": "Revised", "version": 1}
            target = url + "/" + parent
            other_url = "/api/tasks/" + other["code"] + "/comments"
            self.assertEqual(self.client.patch(target, json=edit).status_code, 403)
            self.assertEqual(self.client.delete(target).status_code, 403)
            self.assertEqual(manager.patch(other_url + "/" + parent, json=edit).status_code, 404)
            self.assertEqual(manager.patch(target, json=edit).status_code, 200)
            self.assertEqual(manager.patch(target, json=edit).status_code, 409)
            reply = {"text": "Reply", "parent_id": parent}
            self.assertEqual(self.staff_client.post(other_url, json=reply).status_code, 404)
            child = self.staff_client.post(url, json=reply).json()["id"]
            grandchild = self.client.post(url, json={"parent_id": child, "text": "OK"}).json()["id"]
            rows = self.client.get(path).json()["comments"]
            self.assertEqual([r["parent_id"] for r in rows], [None, parent, child])
            self.assertTrue(rows[0]["edited_at"])
            self.assertEqual(rows[0]["text"], "Revised")
            self.assertEqual(manager.get("/api/notifications").json()["unread"], 1)
            self.assertEqual(manager.delete(target).status_code, 200)
            self.assertEqual(manager.patch(target, json=edit).status_code, 404)
            self.assertEqual(self.client.post(url, json=reply).status_code, 404)
            self.assertEqual(manager.put(target + "/reaction", json={"emoji": "👍"}).status_code, 404)
            rows = self.client.get(path).json()["comments"]
            self.assertTrue(rows[0]["deleted"])
            self.assertEqual(rows[0]["text"], "")
            self.assertEqual(rows[1]["text"], "Reply")
            self.assertEqual(self.staff_client.delete(url + "/" + child).status_code, 200)
            self.assertEqual(len(self.client.get(path).json()["comments"]), 3)
            self.assertEqual(self.client.delete(url + "/" + grandchild).status_code, 200)
            self.assertEqual(self.client.get(path).json()["comments"], [])

    def test_comment_files_are_private_and_bound_to_live_comment(self):
        task, _ = self.create()
        path = "/api/tasks/" + task["code"]
        url = path + "/comments"
        client = self.staff_client
        files = [
            client.post("/api/task-uploads", files={"file": (name, b"example")}).json()["id"]
            for name in ["test.jpg", "test.pdf", "test.xls"]
        ]
        self.assertEqual(client.post(url, json={"text": " "}).status_code, 422)
        self.assertEqual(self.client.post(url, json={"attachment_ids": files}).status_code, 400)
        item = client.post(url, json={"attachment_ids": files}).json()["id"]
        target = url + "/" + item
        row = self.client.get(path).json()["comments"][0]
        self.assertEqual([a["id"] for a in row["attachments"]], files)
        self.assertEqual(row["attachments"][0]["mime"], "image/jpeg")
        self.assertEqual(row["attachments"][1]["mime"], "application/pdf")
        link = row["attachments"][1]["url"]
        self.assertEqual(self.client.get(link).content, b"example")
        anonymous = TestClient(app, base_url=config().public_url)
        self.addCleanup(anonymous.close)
        self.assertIn(anonymous.get(link).status_code, (401, 403))
        self.assertEqual(client.patch(target, json={"text": "Caption", "version": 1}).status_code, 200)
        self.assertEqual(client.get(link).status_code, 200)
        self.assertEqual(client.patch(target, json={
            "text": "Updated", "attachment_ids": [files[0]], "version": 2
        }).status_code, 200)
        self.assertEqual(client.get(link).status_code, 404)
        self.assertEqual(client.delete(target).status_code, 200)
        self.assertEqual(client.get(row["attachments"][0]["url"]).status_code, 404)

    def test_reactions_are_per_user_and_do_not_reorder_comments(self):
        task, _ = self.create()
        path = "/api/tasks/" + task["code"]
        comment = self.staff_client.post(path + "/comments", json={"text": "Hello"}).json()["id"]
        url = path + "/comments/" + comment + "/reaction"
        before = self.client.get(path).json()["comments"][0]
        self.assertEqual(self.client.put(url, json={"emoji": "invalid"}).status_code, 422)
        for emoji in ("😊", "🤝", "🤝"):
            self.assertEqual(self.client.put(url, json={"emoji": emoji}).status_code, 200)
        self.assertEqual(self.staff_client.put(url, json={"emoji": "👍"}).status_code, 200)
        row = self.client.get(path).json()["comments"][0]
        self.assertEqual({r["user_id"]: r["emoji"] for r in row["reactions"]},
                         {self.admin: "🤝", self.staff: "👍"})
        self.assertEqual(row["created_at"], before["created_at"])
        self.assertIsNone(row["edited_at"])
        self.assertEqual(self.client.put(url, json={"emoji": None}).status_code, 200)
        remaining = self.client.get(path).json()["comments"][0]["reactions"]
        self.assertEqual([r["user_id"] for r in remaining], [self.staff])

    def test_mentions_notifications_cannot_mark_another_users_notifications(self):
        task, _ = self.create()
        with SessionLocal() as db:
            before = db.scalar(
                select(func.count())
                .select_from(Notification)
                .where(Notification.user_id == self.other)
            )
        response = self.staff_client.post(
            "/api/tasks/" + task["id"] + "/comments",
            json={"text": "@manager Please review", "mentions": [self.other]},
        )
        self.assertEqual(response.status_code, 201, response.text)
        with SessionLocal() as db:
            after = db.scalar(
                select(func.count())
                .select_from(Notification)
                .where(Notification.user_id == self.other)
            )
            self.assertEqual(after, before + 1)
        notices = self.client.get("/api/notifications").json()["items"]
        self.staff_client.post("/api/notifications/read", json={"ids": [n["id"] for n in notices]})
        self.assertTrue(
            all(n["read_at"] is None for n in self.client.get("/api/notifications").json()["items"])
        )
        self.client.post("/api/notifications/read", json={"ids": [n["id"] for n in notices]})
        self.assertEqual(self.client.get("/api/notifications").json()["unread"], 0)

    def test_daily_reminder_deduplicates_and_ignores_completed_tasks(self):
        task, _ = self.create(due_at=(now() - timedelta(days=2)).isoformat())
        completed, _ = self.create(
            due_at=(now() - timedelta(days=2)).isoformat(), status_id=self.statuses[2]["id"]
        )
        with SessionLocal() as db:
            for key, value in [
                ("tasks.timezone", "UTC"),
                ("tasks.reminder_hour", 0),
                ("tasks.workdays", "1,2,3,4,5,6,7"),
            ]:
                put_setting(db, key, value, False, self.admin)
            db.commit()
        invalidate_settings()
        overdue_reminders()
        overdue_reminders()
        with SessionLocal() as db:
            reminders = db.scalars(
                select(Notification).where(
                    Notification.kind == "task.overdue",
                    Notification.user_id.in_([self.admin, self.staff]),
                )
            ).all()
            self.assertEqual(len([n for n in reminders if n.payload["task_id"] == task["id"]]), 2)
            self.assertEqual(
                len([n for n in reminders if n.payload["task_id"] == completed["id"]]), 0
            )

    def test_security_and_no_null_status(self):
        with TestClient(app, base_url=config().public_url) as anonymous:
            self.assertEqual(anonymous.get("/api/tasks").status_code, 401)
            self.assertEqual(anonymous.get("/api/notifications").status_code, 401)
        task, _ = self.create()
        response = self.client.patch(
            "/api/tasks/" + task["id"],
            json={"version": 1, "title": "Bad"},
            headers={"X-CSRF-Token": "bad"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.get("/api/tasks/" + task["id"]).json()["version"], 1)
        with SessionLocal() as db:
            self.assertEqual(
                db.scalar(
                    select(func.count())
                    .select_from(TaskHistory)
                    .where(TaskHistory.task_id == task["id"])
                ),
                1,
            )
