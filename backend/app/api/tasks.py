import csv
import io
import re
import uuid
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import String, case, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.api.auth import admin_user, current_user
from app.api.inbox import attachment_response, upload
from app.core.db import get_db
from app.core.security import file_signer
from app.core.settings import get_setting
from app.models import (
    Attachment,
    AuditEvent,
    Board,
    Conversation,
    Customer,
    Notification,
    Setting,
    Task,
    TaskComment,
    TaskHistory,
    TaskType,
    User,
    now,
    uid,
)
from app.services.customers import attach_conversation, customer_row, structure_lock
from app.services.task_document import validate_document
from app.services.tasks import history, notify, publish_tasks, system_note

router = APIRouter(prefix="/api", tags=["tasks"])


@router.post("/task-uploads", status_code=201)
def task_upload(
    file: UploadFile = File(), user=Depends(current_user), db: Session = Depends(get_db)
):
    return upload(file, user, db)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class TaskFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    view: Literal["all", "open", "mine", "created", "overdue"] = "all"
    sort: Literal["updated", "due", "created", "number"] = "updated"
    kanban_sort: Literal["manual", "updated", "due", "created", "number"] = "manual"
    board_id: str = Field("", max_length=36)
    status_id: str = Field("", max_length=36)
    type_id: str = Field("", max_length=36)
    author_id: str = Field("", max_length=36)
    assignee_id: str = Field("", max_length=36)
    label: str = Field("", max_length=200)
    q: str = Field("", max_length=200)
    created_from: datetime | None = None
    created_to: datetime | None = None
    related_me: Literal["true"] | None = None


def task_filter_key(user_id: str, user=Depends(current_user)):
    if user_id != user.id:
        raise HTTPException(403, "Доступны только свои настройки")
    return f"tasks.filters.{user.id}"


@router.get("/users/{user_id}/task-filters")
def read_task_filters(key=Depends(task_filter_key), db: Session = Depends(get_db)):
    row = db.get(Setting, key)
    return row.value["value"] if row else {"view": "all"}


@router.put("/users/{user_id}/task-filters")
def save_task_filters(body: TaskFilters, key=Depends(task_filter_key), db: Session = Depends(get_db)):
    filters = body.model_dump(mode="json", exclude_defaults=True)
    filters["view"] = body.view
    value = {"value": filters}
    statement = insert(Setting).values(key=key, value=value, is_secret=False)
    db.execute(statement.on_conflict_do_update(
        index_elements=[Setting.key], set_={"value": value, "updated_at": now()}
    ))
    db.commit()
    return filters


class TaskFields(Input):
    title: str = Field(min_length=1, max_length=250)
    board_id: str
    type_id: str
    status_id: str | None = None
    description: str = Field("", max_length=20000)
    description_doc: dict | None = None
    priority: Literal["low", "normal", "high", "urgent"] = "normal"
    assignee_id: str | None = None
    due_at: datetime | None = None
    due_date_only: bool = False
    conversation_id: str | None = None
    customer_id: str | None = None
    order_no: str = Field("", max_length=100)
    labels: list[str] = Field(default_factory=list, max_length=30)
    watchers: list[str] = Field(default_factory=list, max_length=50)
    attachment_ids: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("due_at")
    @classmethod
    def aware_date(cls, value):
        if value is not None and value.tzinfo is None:
            raise ValueError("Specify timezone")
        return value

    @field_validator("labels")
    @classmethod
    def clean_labels(cls, value):
        if any(not x.strip() or len(x.strip()) > 60 for x in value):
            raise ValueError("Invalid label")
        return list(dict.fromkeys(x.strip() for x in value))


class TaskCreate(TaskFields):
    client_id: uuid.UUID


class TaskPatch(Input):
    version: int = Field(ge=1)
    title: str | None = None
    description: str | None = None
    description_doc: dict | None = None
    board_id: str | None = None
    type_id: str | None = None
    status_id: str | None = None
    priority: str | None = None
    assignee_id: str | None = None
    due_at: datetime | None = None
    due_date_only: bool | None = None
    conversation_id: str | None = None
    customer_id: str | None = None
    order_no: str | None = None
    labels: list[str] | None = None
    watchers: list[str] | None = None
    attachment_ids: list[str] | None = None
    completion_comment: str = Field("", max_length=5000)


def board_row(db, board_id, lock=False):
    query = select(Board).where(Board.id == board_id)
    board = db.scalar(query.with_for_update() if lock else query)
    if not board:
        raise HTTPException(404, "Доска не найдена")
    return board


def state(board, status_id):
    item = next((s for s in board.statuses if s["id"] == status_id), None)
    if not item:
        raise HTTPException(400, "Статус не принадлежит выбранной доске")
    return item


def member(db, value):
    if value:
        user = db.get(User, value, with_for_update={"read": True}, populate_existing=True)
        if not user or not user.active:
            raise HTTPException(400, "Выберите действующего сотрудника")


def validate_fields(db, fields, actor, old=None):
    validate_document(fields.description_doc, fields.attachment_ids)
    member(db, fields.assignee_id)
    for item in fields.watchers:
        member(db, item)
    kind = db.get(TaskType, fields.type_id)
    if not kind or (not kind.active and (not old or old.type_id != kind.id)):
        raise HTTPException(400, "Выберите действующий тип задачи")
    if fields.customer_id:
        customer_row(db, fields.customer_id)
    if fields.conversation_id:
        conversation = db.get(Conversation, fields.conversation_id)
        if not conversation:
            raise HTTPException(400, "Диалог не найден")
        attach_conversation(db, conversation)
        if fields.customer_id and fields.customer_id != conversation.customer_id:
            raise HTTPException(400, "Диалог принадлежит другому клиенту")
        fields.customer_id = conversation.customer_id
    for file_id in fields.attachment_ids:
        attachment = db.get(Attachment, file_id)
        if not attachment or (
            attachment.uploaded_by != actor and (not old or file_id not in old.attachment_ids)
        ):
            raise HTTPException(400, "Недоступное вложение")


def task_row(db, key, lock=False):
    if re.fullmatch(r"T-[0-9]{1,18}", key):
        query = select(Task).where(Task.number == int(key[2:]))
    else:
        query = select(Task).where(Task.id == key)
    task = db.scalar(query.with_for_update() if lock else query)
    if not task:
        raise HTTPException(404, "Задача не найдена")
    return task


def person(db, user_id):
    user = db.get(User, user_id) if user_id else None
    return user.name if user else "Не назначен"


def describe(task, db):
    board = db.get(Board, task.board_id)
    kind = db.get(TaskType, task.type_id)
    conversation = db.get(Conversation, task.conversation_id) if task.conversation_id else None
    customer_name = ""
    if conversation:
        customer_name = conversation.name or conversation.phone
        if len(conversation.onec_clients) == 1:
            customer_name = conversation.onec_clients[0].get("name") or customer_name
    customer = db.get(Customer, task.customer_id) if task.customer_id else None
    if customer and (customer.name_manual or not customer_name):
        customer_name = customer.name or customer_name
    return {
        **{name: getattr(task, name) for name in TaskFields.model_fields if name != "description_doc"},
        "id": task.id,
        "number": task.number,
        "code": f"T-{task.number}",
        "version": task.version,
        "author_id": task.author_id,
        "author_name": person(db, task.author_id),
        "assignee_name": person(db, task.assignee_id),
        "conversation_medium": conversation.chat_type if conversation else None,
        "board_name": board.name,
        "status": state(board, task.status_id),
        "type_name": kind.name,
        "customer_name": customer_name,
        "created_at": task.created_at,
        "updated_at": task.updated_at,
        "completed_at": task.completed_at,
        "overdue": bool(task.due_at and task.due_at < now() and not task.completed_at),
    }


@router.get("/task-order-numbers")
def known_order_numbers(
    q: str = Query("", max_length=100), user=Depends(current_user), db: Session = Depends(get_db)
):
    # Only numbers already available in CRM, including confirmed 1C customer snapshots.
    from app.services.onec_customers import connection_settings

    settings, fingerprint = connection_settings(db)
    rows = db.scalars(text("""
        SELECT DISTINCT n FROM (
            SELECT order_no AS n FROM tasks
            UNION ALL SELECT jsonb_array_elements_text(order_numbers) FROM customers
            UNION ALL SELECT jsonb_array_elements_text(order_numbers) FROM conversations
            UNION ALL SELECT jsonb_array_elements_text(onec_clients->0->'realizations')
                FROM conversations WHERE onec_config = :config AND jsonb_array_length(onec_clients) = 1
        ) AS orders
        WHERE n <> '' AND strpos(lower(n), lower(:query)) > 0
        ORDER BY n DESC LIMIT 50
    """), {"query": q.strip(), "config": fingerprint if all(settings) else None})
    return [{"number": number} for number in rows]


@router.post("/tasks", status_code=201)
def create_task(body: TaskCreate, user=Depends(current_user), db: Session = Depends(get_db)):
    structure_lock(db)
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": "task:" + str(body.client_id)},
    )
    existing = db.scalar(select(Task).where(Task.client_id == str(body.client_id)))
    if existing:
        if existing.author_id != user.id:
            raise HTTPException(409, "Идентификатор уже использован")
        return describe(existing, db)
    board = board_row(db, body.board_id, lock=True)
    if board.archived:
        raise HTTPException(400, "Доска в архиве")
    fields = TaskFields(**body.model_dump(exclude={"client_id"}))
    fields.status_id = fields.status_id or board.statuses[0]["id"]
    status = state(board, fields.status_id)
    validate_fields(db, fields, user.id)
    task = Task(
        **fields.model_dump(),
        client_id=str(body.client_id),
        author_id=user.id,
        completed_at=now() if status["terminal"] else None,
    )
    db.add(task)
    db.flush()
    history(db, task, user.id, {"created": [None, f"T-{task.number}"]})
    notify(
        db,
        task,
        [task.assignee_id, *task.watchers],
        user.id,
        "task.created",
        "Создана новая задача",
    )
    system_note(db, task, user.id, "создана")
    db.commit()
    publish_tasks()
    return describe(task, db)


def apply_change(db, task, fields, actor, comment=""):
    status = state(db.get(Board, fields.board_id), fields.status_id)
    changes = {
        key: (getattr(task, key), value)
        for key, value in fields.model_dump().items()
        if getattr(task, key) != value
    }
    if not changes:
        # A terminal status may already have been autosaved while the optional
        # completion note was still being composed. Version the separate submit.
        if comment and task.completed_at:
            task.updated_at, task.version = now(), task.version + 1
            db.add(TaskComment(task_id=task.id, author_id=actor, body=comment, mentions=[]))
        return
    was_done = bool(task.completed_at)
    for key, (_, value) in changes.items():
        setattr(task, key, value)
    task.completed_at = (task.completed_at or now()) if status["terminal"] else None
    task.updated_at, task.version = now(), task.version + 1
    # Do not duplicate the entire document in every autosave and history response.
    if "description_doc" in changes:
        del changes["description_doc"]
        if "description" not in changes:
            changes["formatting"] = (None, True)
    history(db, task, actor, changes)
    if "assignee_id" in changes:
        notify(db, task, [task.assignee_id], actor, "task.assigned", "Вам назначена задача")
    if "due_at" in changes:
        notify(db, task, [task.assignee_id], actor, "task.due", "Изменён срок задачи")
    if "status_id" in changes or "board_id" in changes:
        # A card entering a column starts at its top. Edits keep its position.
        task.kanban_rank = text("DEFAULT")
        notify(
            db,
            task,
            [task.author_id, *(task.watchers if task.completed_at else [])],
            actor,
            "task.status",
            "Статус: " + status["name"],
        )
    if task.completed_at and not was_done:
        system_note(db, task, actor, "завершена («" + status["name"] + "»)", comment)
    elif was_done and not task.completed_at:
        system_note(db, task, actor, "открыта заново")
    if comment:
        db.add(TaskComment(task_id=task.id, author_id=actor, body=comment, mentions=[]))


@router.patch("/tasks/{key}")
def patch_task(
    key: str, body: TaskPatch, user=Depends(current_user), db: Session = Depends(get_db)
):
    structure_lock(db)
    original = task_row(db, key)
    target_id = body.board_id or original.board_id
    # Same lock order as status removal; serializes transitions with board edits.
    for board_id in sorted({original.board_id, target_id}):
        board_row(db, board_id, lock=True)
    db.expire(original)
    task = task_row(db, key, lock=True)
    if task.version != body.version:
        raise HTTPException(409, "Задачу уже изменили. Обновите карточку и повторите действие")
    values = body.model_dump(exclude_unset=True, exclude={"version", "completion_comment"})
    if any(
        value is None
        and key not in ("assignee_id", "due_at", "conversation_id", "customer_id", "description_doc")
        for key, value in values.items()
    ):
        raise HTTPException(422, "Пустое значение недопустимо")
    if "board_id" in values and values["board_id"] != task.board_id:
        board = board_row(db, values["board_id"])
        if board.archived:
            raise HTTPException(400, "Доска в архиве")
        values.setdefault("status_id", board.statuses[0]["id"])
    if "description" in values and "description_doc" not in values:
        values["description_doc"] = None  # Plain text sent by an older client.
    from pydantic import ValidationError

    try:
        fields = TaskFields(**{**{k: getattr(task, k) for k in TaskFields.model_fields}, **values})
    except ValidationError:
        raise HTTPException(422, "Проверьте заполнение полей задачи") from None
    validate_fields(db, fields, user.id, task)
    apply_change(db, task, fields, user.id, body.completion_comment)
    db.commit()
    publish_tasks()
    return describe(task, db)


class TaskReorder(Input):
    board_id: str = Field(min_length=1, max_length=36)
    status_id: str = Field(min_length=1, max_length=36)
    anchor_id: str = Field(min_length=1, max_length=36)
    placement: Literal["before", "after"]


@router.post("/tasks/{task_id}/reorder")
def reorder_task(
    task_id: str, body: TaskReorder, user=Depends(current_user), db: Session = Depends(get_db)
):
    # Creation, transitions and column edits take this same lock. Always use
    # the complete column so filtered or paginated views cannot lose cards.
    board = board_row(db, body.board_id, lock=True)
    if board.archived:
        raise HTTPException(400, "Доска в архиве")
    state(board, body.status_id)
    rows = db.execute(
        select(Task.id, Task.kanban_rank)
        .where(Task.board_id == board.id, Task.status_id == body.status_id)
        .order_by(Task.kanban_rank.desc(), Task.id)
    ).all()
    ids = [row.id for row in rows]
    if task_id == body.anchor_id:
        raise HTTPException(422, "Выберите другую задачу для переноса")
    if task_id not in ids or body.anchor_id not in ids:
        raise HTTPException(409, "Состав колонки изменился. Повторите перенос")
    ids.remove(task_id)
    index = ids.index(body.anchor_id) + int(body.placement == "after")
    ids.insert(index, task_id)

    # Reuse the column's slots. Leave other columns, timestamps, optimistic
    # versions and assignment/status notifications untouched.
    changes = [
        {"id": key, "kanban_rank": row.kanban_rank}
        for key, row in zip(ids, rows, strict=True)
        if key != row.id
    ]
    if changes:
        db.execute(update(Task), changes)
        db.commit()
        publish_tasks()
    return {"moved": bool(changes)}


def filtered_tasks(
    q: str = Query("", max_length=200),
    board_id: str | None = None,
    status_id: str | None = None,
    type_id: str | None = None,
    author_id: str | None = None,
    assignee_id: str | None = None,
    conversation_id: str | None = None,
    customer_id: str | None = None,
    label: str | None = None,
    view: Literal["all", "open", "mine", "created", "overdue"] = "open",
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    due_from: datetime | None = None,
    due_to: datetime | None = None,
    sort: Literal["manual", "updated", "due", "created", "number"] = "updated",
    related_me: bool = False,
    user=Depends(current_user),
):
    query = select(Task)
    for name, value in [
        ("board_id", board_id),
        ("status_id", status_id),
        ("type_id", type_id),
        ("author_id", author_id),
        ("conversation_id", conversation_id),
        ("customer_id", customer_id),
    ]:
        if value:
            query = query.where(getattr(Task, name) == value)
    if assignee_id:
        query = query.where(
            Task.assignee_id.is_(None)
            if assignee_id == "unassigned"
            else Task.assignee_id == assignee_id
        )
    if view != "all":
        query = query.where(Task.completed_at.is_(None))
    if view == "mine":
        query = query.where(Task.assignee_id == user.id)
    if view == "created":
        query = query.where(Task.author_id == user.id)
    if view == "overdue":
        query = query.where(Task.due_at < now())
    if related_me:
        query = query.where(or_(Task.author_id == user.id, Task.assignee_id == user.id))
    if q:
        number_matches = []
        number = re.fullmatch(r"(T-)?([0-9]+)", q.strip(), re.IGNORECASE)
        if number:
            prefix, digits = number.groups()
            number_matches.append(Task.number.cast(String).contains(digits))
            # A full code with leading zeros historically resolved to the unpadded number.
            if prefix and digits.startswith("0") and len(digits) <= 18:
                number_matches.append(Task.number == int(digits))
        query = query.where(
            or_(
                Task.customer_id.in_(
                    select(Customer.id).where(Customer.name.icontains(q, autoescape=True))
                ),
                Task.title.ilike("%" + q + "%"),
                Task.order_no.ilike("%" + q + "%"),
                Task.description.ilike("%" + q + "%"),
                Task.conversation_id.in_(
                    select(Conversation.id).where(
                        or_(
                            Conversation.name.ilike("%" + q + "%"),
                            Conversation.phone.ilike("%" + q + "%"),
                        )
                    )
                ),
                *number_matches,
            )
        )
    if label:
        query = query.where(Task.labels.contains([label]))
    for column, lower, upper in [
        (Task.created_at, created_from, created_to),
        (Task.due_at, due_from, due_to),
    ]:
        if any(x and x.tzinfo is None for x in (lower, upper)):
            raise HTTPException(422, "Укажите часовой пояс даты")
        if lower:
            query = query.where(column >= lower)
        if upper:
            query = query.where(column < upper)
    if sort == "manual":
        return query.order_by(Task.kanban_rank.desc(), Task.id)
    return (
        query.order_by(Task.due_at.asc().nulls_last(), Task.id)
        if sort == "due"
        else query.order_by(
            {"updated": Task.updated_at, "created": Task.created_at, "number": Task.number}[
                sort
            ].desc(),
            Task.id,
        )
    )


@router.get("/tasks")
def list_tasks(
    query=Depends(filtered_tasks),
    db: Session = Depends(get_db),
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=200),
):
    total = db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    return {
        "total": total,
        "items": [describe(t, db) for t in db.scalars(query.offset(offset).limit(limit))],
    }


def csv_response(rows, filename):
    output = io.StringIO()
    writer = csv.writer(output)
    for row in rows:
        writer.writerow(
            [
                ("'" + str(cell)) if str(cell).lstrip().startswith(("=", "+", "-", "@")) else cell
                for cell in row
            ]
        )
    return Response(
        "\ufeff" + output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/tasks/export")
def export_tasks(query=Depends(filtered_tasks), db: Session = Depends(get_db)):
    tasks = db.scalars(query.limit(10001)).all()
    if len(tasks) > 10000:
        raise HTTPException(400, "Сузьте фильтр: экспорт ограничен 10 000 задач")
    rows = [
        [
            "Номер",
            "Заголовок",
            "Доска",
            "Статус",
            "Тип",
            "Автор",
            "Исполнитель",
            "Срок UTC",
            "Создана UTC",
            "Закрыта UTC",
            "Заказ",
        ]
    ]
    for task in tasks:
        item = describe(task, db)
        rows.append(
            [
                item[k] or ""
                for k in [
                    "code",
                    "title",
                    "board_name",
                    "status",
                    "type_name",
                    "author_name",
                    "assignee_name",
                    "due_at",
                    "created_at",
                    "completed_at",
                    "order_no",
                ]
            ]
        )
        rows[-1][3] = item["status"]["name"]
    return csv_response(rows, "tasks.csv")


@router.get("/tasks/{key}")
def task_detail(key: str, user=Depends(current_user), db: Session = Depends(get_db)):
    task = task_row(db, key)
    result = describe(task, db)
    result["description_doc"] = task.description_doc
    result["description_reactions"] = [
        {"user_id": uid, "name": person(db, uid), "emoji": emoji}
        for uid, emoji in task.description_reactions.items()
    ]
    result["comments"] = describe_comments(db, task)
    result["comment_emoji"] = COMMENT_EMOJI
    result["history"] = [
        {
            "id": h.id,
            "user_name": person(db, h.user_id),
            "changes": changes,
            "created_at": h.created_at,
        }
        for h in db.scalars(
            select(TaskHistory)
            .where(TaskHistory.task_id == task.id)
            .order_by(TaskHistory.created_at.desc())
            .limit(200)
        )
        if (changes := {k: v for k, v in h.changes.items() if k not in ("part_no", "quantity")})
    ]
    result["attachments"] = [
        {
            "id": a.id,
            "name": a.filename,
            "size": a.size,
            "url": "/api/files/" + file_signer().dumps(a.id),
        }
        for a in db.scalars(select(Attachment).where(Attachment.id.in_(task.attachment_ids)))
    ]
    return result


COMMENT_EMOJI = ("👍", "❤️", "😂", "😮", "😢", "🙏", "🤝", "👏", "🔥", "✅", "😊", "👎", "🎉", "👀", "🤔", "👌")


def describe_comments(db, task):
    comments = db.scalars(
        select(TaskComment)
        .where(TaskComment.task_id == task.id)
        .order_by(TaskComment.created_at, TaskComment.id)
    ).all()
    # Keep a deleted node only while it connects a visible reply to its ancestors.
    by_id = {c.id: c for c in comments}
    visible: set[str] = set()
    for c in comments:
        if c.deleted_at:
            continue
        while c and c.id not in visible:
            visible.add(c.id)
            c = by_id.get(c.parent_id)
    members = {c.author_id for c in comments}
    members.update(uid for c in comments for uid in c.reactions)
    names = {u.id: u.name for u in db.scalars(select(User).where(User.id.in_(members)))}
    ids = {aid for c in comments for aid in c.attachment_ids}
    files = {a.id: a for a in db.scalars(select(Attachment).where(Attachment.id.in_(ids)))}
    return [
        {
            "id": c.id,
            "author_id": c.author_id,
            "author_name": names.get(c.author_id, "Сотрудник"),
            "parent_id": c.parent_id,
            "text": c.body,
            "mentions": c.mentions,
            "created_at": c.created_at,
            "edited_at": c.edited_at,
            "deleted": bool(c.deleted_at),
            "version": c.version,
            "attachments": [
                {
                    "id": a.id, "name": a.filename, "size": a.size, "mime": a.mime,
                    "url": f"/api/tasks/{task.id}/comments/{c.id}/files/{a.id}",
                }
                for aid in c.attachment_ids if (a := files.get(aid))
            ],
            "reactions": [
                {"user_id": uid, "name": names.get(uid, "Сотрудник"), "emoji": emoji}
                for uid, emoji in c.reactions.items()
            ],
        }
        for c in comments if c.id in visible
    ]


def live_comment(db, task, comment_id, author=None):
    item = db.get(TaskComment, comment_id)
    if not item or item.task_id != task.id or item.deleted_at:
        raise HTTPException(404, "Комментарий не найден или уже удалён")
    if author is not None and item.author_id != author:
        raise HTTPException(403, "Изменять и удалять комментарий может только его автор")
    return item


@router.get("/tasks/{key}/comments/{comment_id}/files/{file_id}")
def comment_file(
    key: str, comment_id: str, file_id: str, preview: int | None = Query(None, ge=1, le=640),
    user=Depends(current_user), db: Session = Depends(get_db),
):
    item = live_comment(db, task_row(db, key), comment_id)
    if file_id not in item.attachment_ids:
        raise HTTPException(404, "Вложение не найдено")
    return attachment_response(db, file_id, preview)


class CommentInput(Input):
    text: str = Field("", max_length=10000)
    mentions: list[str] = Field(default_factory=list, max_length=50)
    attachment_ids: list[str] = Field(default_factory=list, max_length=20)


class NewComment(CommentInput):
    parent_id: str | None = Field(None, min_length=1, max_length=36)


class EditComment(CommentInput):
    version: int = Field(ge=1)


def comment_fields(db, body, actor, old=None):
    mentions = list(dict.fromkeys(body.mentions))
    files = list(dict.fromkeys(body.attachment_ids))
    if old:
        if "mentions" not in body.model_fields_set:
            mentions = old.mentions
        if "attachment_ids" not in body.model_fields_set:
            files = old.attachment_ids
    if not body.text and not files:
        raise HTTPException(422, "Добавьте текст или файл")
    for item in set(mentions) - set(old.mentions if old else []):
        if not item:
            raise HTTPException(400, "Выберите сотрудника")
        member(db, item)
    if files:
        owned = db.scalars(select(Attachment.id).where(
            Attachment.id.in_(files), Attachment.uploaded_by == actor
        )).all()
        if len(owned) != len(files):
            raise HTTPException(400, "Недоступное вложение")
    return {"body": body.text, "mentions": mentions, "attachment_ids": files}


@router.post("/tasks/{key}/comments", status_code=201)
def comment(
    key: str, body: NewComment, user=Depends(current_user), db: Session = Depends(get_db)
):
    task = task_row(db, key, lock=True)
    parent = live_comment(db, task, body.parent_id) if body.parent_id else None
    item = TaskComment(
        task_id=task.id, author_id=user.id, parent_id=body.parent_id,
        **comment_fields(db, body, user.id),
    )
    db.add(item)
    task.updated_at = now()
    notify(
        db, task,
        [task.author_id, task.assignee_id, *task.watchers, *item.mentions,
         parent.author_id if parent else None],
        user.id, "task.comment",
        "Новый ответ на комментарий" if parent else "Новый комментарий к задаче",
    )
    db.commit()
    publish_tasks()
    return {"ok": True, "id": item.id}


@router.patch("/tasks/{key}/comments/{comment_id}")
def edit_comment(
    key: str, comment_id: str, body: EditComment,
    user=Depends(current_user), db: Session = Depends(get_db),
):
    task = task_row(db, key, lock=True)
    item = live_comment(db, task, comment_id, user.id)
    if body.version != item.version:
        raise HTTPException(409, "Комментарий изменился. Откройте его для редактирования заново")
    fields = comment_fields(db, body, user.id, item)
    if all(getattr(item, k) == v for k, v in fields.items()):
        return {"ok": True}
    added = set(fields["mentions"]) - set(item.mentions)
    for k, v in fields.items():
        setattr(item, k, v)
    item.version += 1
    item.edited_at = task.updated_at = now()
    notify(db, task, added, user.id, "task.comment", "Вас упомянули в комментарии")
    db.commit()
    publish_tasks()
    return {"ok": True}


@router.delete("/tasks/{key}/comments/{comment_id}")
def delete_comment(
    key: str, comment_id: str, user=Depends(current_user), db: Session = Depends(get_db),
):
    task = task_row(db, key, lock=True)
    item = live_comment(db, task, comment_id, user.id)
    item.body, item.mentions, item.attachment_ids, item.reactions = "", [], [], {}
    item.deleted_at = task.updated_at = now()
    db.commit()
    publish_tasks()
    return {"ok": True}


class CommentReaction(Input):
    emoji: str | None


def updated_reactions(existing, actor, body):
    reactions = dict(existing)
    if body.emoji is None:
        reactions.pop(actor, None)
    elif body.emoji in COMMENT_EMOJI:
        reactions[actor] = body.emoji
    else:
        raise HTTPException(422, "Выберите реакцию из списка")
    return reactions


@router.put("/tasks/{key}/reaction")
def react_to_description(
    key: str, body: CommentReaction, user=Depends(current_user), db: Session = Depends(get_db)
):
    task = task_row(db, key, lock=True)
    task.description_reactions = updated_reactions(task.description_reactions, user.id, body)
    db.commit()
    publish_tasks()
    return {"ok": True}


@router.put("/tasks/{key}/comments/{comment_id}/reaction")
def react_to_comment(
    key: str, comment_id: str, body: CommentReaction,
    user=Depends(current_user), db: Session = Depends(get_db),
):
    # All mutations lock the same task first, including concurrent reactions.
    task = task_row(db, key, lock=True)
    item = live_comment(db, task, comment_id)
    item.reactions = updated_reactions(item.reactions, user.id, body)
    db.commit()
    publish_tasks()
    return {"ok": True}


class BoardInput(Input):
    name: str = Field(min_length=1, max_length=80)
    position: int = Field(0, ge=0, le=10000)
    archived: bool = False


def describe_board(board):
    return {
        "id": board.id,
        "name": board.name,
        "position": board.position,
        "archived": board.archived,
        "statuses": sorted(board.statuses, key=lambda s: s["position"]),
    }


@router.get("/boards")
def boards(user=Depends(current_user), db: Session = Depends(get_db)):
    return [
        describe_board(b) for b in db.scalars(select(Board).order_by(Board.position, Board.name))
    ]


@router.post("/boards", status_code=201)
def create_board(body: BoardInput, user=Depends(admin_user), db: Session = Depends(get_db)):
    if db.scalar(select(Board.id).where(Board.name == body.name)):
        raise HTTPException(409, "Доска с таким именем уже есть")
    board = Board(
        **body.model_dump(),
        statuses=[
            {"id": uid(), "name": name, "color": color, "position": i, "terminal": i == 2}
            for i, (name, color) in enumerate(
                [("Новая", "blue"), ("В работе", "orange"), ("Готово", "green")]
            )
        ],
    )
    db.add(board)
    db.flush()
    db.add(AuditEvent(user_id=user.id, action="board.created", target=board.id))
    db.commit()
    publish_tasks()
    return describe_board(board)


@router.put("/boards/{board_id}")
def edit_board(
    board_id: str, body: BoardInput, user=Depends(admin_user), db: Session = Depends(get_db)
):
    board = board_row(db, board_id, lock=True)
    if db.scalar(select(Board.id).where(Board.name == body.name, Board.id != board.id)):
        raise HTTPException(409, "Доска с таким именем уже есть")
    for key, value in body.model_dump().items():
        setattr(board, key, value)
    db.add(AuditEvent(user_id=user.id, action="board.updated", target=board.id))
    db.commit()
    publish_tasks()
    return describe_board(board)


class StatusInput(Input):
    name: str = Field(min_length=1, max_length=80)
    color: Literal["gray", "blue", "orange", "green", "red", "violet", "teal"] = "blue"
    terminal: bool = False
    position: int = Field(0, ge=0, le=1000)


def place_status(board, status):
    """Insert at the requested slot, including when another column already occupies it."""
    ordered = sorted(board.statuses, key=lambda item: item["position"])
    ordered = [item for item in ordered if item["id"] != status["id"]]
    ordered.insert(status["position"], status)
    board.statuses = [{**item, "position": i} for i, item in enumerate(ordered)]


@router.post("/boards/{board_id}/statuses", status_code=201)
def create_status(
    board_id: str, body: StatusInput, user=Depends(admin_user), db: Session = Depends(get_db)
):
    board = board_row(db, board_id, lock=True)
    if len(board.statuses) >= 20 or any(s["name"] == body.name for s in board.statuses):
        raise HTTPException(400, "Имя занято или достигнут лимит 20 статусов")
    place_status(board, {**body.model_dump(), "id": uid()})
    db.add(AuditEvent(user_id=user.id, action="board.status_created", target=board.id))
    db.commit()
    publish_tasks()
    return describe_board(board)


@router.put("/boards/{board_id}/statuses/{status_id}")
def edit_status(
    board_id: str,
    status_id: str,
    body: StatusInput,
    user=Depends(admin_user),
    db: Session = Depends(get_db),
):
    board = board_row(db, board_id, lock=True)
    old = state(board, status_id)
    if any(s["name"] == body.name and s["id"] != status_id for s in board.statuses):
        raise HTTPException(400, "Имя статуса уже занято")
    if old["terminal"] != body.terminal and db.scalar(
        select(Task.id).where(Task.board_id == board.id, Task.status_id == status_id).limit(1)
    ):
        raise HTTPException(
            409,
            "В статусе есть задачи. Создайте новый статус и перенесите задачи при удалении старого",
        )
    updated = {**body.model_dump(), "id": status_id}
    if body.position == old["position"]:
        board.statuses = [updated if s["id"] == status_id else s for s in board.statuses]
    else:
        place_status(board, updated)
    db.add(AuditEvent(user_id=user.id, action="board.status_updated", target=board.id))
    db.commit()
    publish_tasks()
    return describe_board(board)


@router.delete("/boards/{board_id}/statuses/{status_id}")
def delete_status(
    board_id: str,
    status_id: str,
    move_to: str,
    user=Depends(admin_user),
    db: Session = Depends(get_db),
):
    board = board_row(db, board_id, lock=True)
    state(board, status_id)
    state(board, move_to)
    if status_id == move_to:
        raise HTTPException(400, "Выберите другой статус")
    tasks = db.scalars(
        select(Task)
        .where(Task.board_id == board_id, Task.status_id == status_id)
        .order_by(Task.id)
        .with_for_update()
    ).all()
    for task in tasks:
        fields = TaskFields(**{k: getattr(task, k) for k in TaskFields.model_fields})
        fields.status_id = move_to
        apply_change(db, task, fields, user.id)
    board.statuses = [s for s in board.statuses if s["id"] != status_id]
    db.add(AuditEvent(user_id=user.id, action="board.status_removed", target=board.id))
    db.commit()
    publish_tasks()
    return describe_board(board)


class TypeInput(Input):
    name: str = Field(min_length=1, max_length=80)
    active: bool = True
    position: int = Field(0, ge=0, le=10000)


@router.get("/task-types")
def task_types(user=Depends(current_user), db: Session = Depends(get_db)):
    return [
        {"id": t.id, "name": t.name, "active": t.active, "position": t.position}
        for t in db.scalars(select(TaskType).order_by(TaskType.position, TaskType.name))
    ]


@router.post("/task-types", status_code=201)
def save_type(
    body: TypeInput,
    type_id: str | None = None,
    user=Depends(admin_user),
    db: Session = Depends(get_db),
):
    kind = db.get(TaskType, type_id) if type_id else TaskType()
    if not kind:
        raise HTTPException(404, "Тип не найден")
    existing = db.scalar(select(TaskType).where(TaskType.name == body.name))
    if existing and existing.id != kind.id:
        raise HTTPException(409, "Тип с таким именем уже есть")
    for key, value in body.model_dump().items():
        setattr(kind, key, value)
    db.add(kind)
    db.flush()
    db.add(AuditEvent(user_id=user.id, action="task_type.updated", target=kind.id))
    db.commit()
    publish_tasks()
    return {"id": kind.id, **body.model_dump()}


@router.get("/reports/assignments")
def assignments(
    start: datetime,
    end: datetime,
    board_id: str | None = None,
    type_id: str | None = None,
    format: Literal["json", "csv"] = "json",
    user=Depends(current_user),
    db: Session = Depends(get_db),
):
    if start.tzinfo is None or end.tzinfo is None or end <= start or (end - start).days > 3660:
        raise HTTPException(422, "Укажите корректный период с часовым поясом")
    query = select(
        Task.author_id,
        Task.assignee_id,
        func.count().label("total"),
        func.count().filter(Task.completed_at.is_(None)).label("open"),
        func.count().filter(Task.completed_at.is_not(None)).label("completed"),
        func.count().filter(Task.completed_at.is_(None), Task.due_at < now()).label("overdue"),
        func.avg(
            case(
                (
                    Task.completed_at.is_not(None),
                    func.extract("epoch", Task.completed_at - Task.created_at) / 3600,
                )
            )
        ).label("hours"),
    ).where(Task.created_at >= start, Task.created_at < end)
    if user.role != "admin":
        query = query.where(or_(Task.author_id == user.id, Task.assignee_id == user.id))
    if board_id:
        query = query.where(Task.board_id == board_id)
    if type_id:
        query = query.where(Task.type_id == type_id)
    rows = []
    for r in db.execute(query.group_by(Task.author_id, Task.assignee_id)).mappings():
        rows.append(
            {
                **dict(r),
                "author_name": person(db, r["author_id"]),
                "assignee_name": person(db, r["assignee_id"]),
                "hours": round(float(r["hours"]), 1) if r["hours"] is not None else None,
            }
        )
    if format == "csv":
        return csv_response(
            [
                [
                    "Автор",
                    "Исполнитель",
                    "Всего",
                    "Открыто",
                    "Завершено",
                    "Просрочено",
                    "Среднее время выполнения, ч",
                ],
                *[
                    [
                        r[k] if r[k] is not None else ""
                        for k in [
                            "author_name",
                            "assignee_name",
                            "total",
                            "open",
                            "completed",
                            "overdue",
                            "hours",
                        ]
                    ]
                    for r in rows
                ],
            ],
            "assignments.csv",
        )
    return {"start": start, "end": end, "rows": rows}


@router.get("/notifications")
def notifications(
    user=Depends(current_user), db: Session = Depends(get_db), offset: int = Query(0, ge=0)
):
    rows = db.scalars(
        select(Notification)
        .where(
            Notification.user_id == user.id,
            or_(Notification.kind.like("task.%"), Notification.kind.in_(("ai.escalation", "order.market"))),
        )
        .order_by(Notification.created_at.desc(), Notification.id)
        .offset(offset)
        .limit(50)
    )
    unread = db.scalar(
        select(func.count())
        .select_from(Notification)
        .where(
            Notification.user_id == user.id,
            or_(Notification.kind.like("task.%"), Notification.kind.in_(("ai.escalation", "order.market"))),
            Notification.read_at.is_(None),
        )
    )
    return {
        "unread": unread,
        "items": [
            {
                "id": n.id,
                "kind": n.kind,
                "payload": n.payload,
                "created_at": n.created_at,
                "read_at": n.read_at,
            }
            for n in rows
        ],
    }


class ReadInput(Input):
    ids: list[str] = Field(max_length=100)


@router.post("/notifications/read")
def read_notifications(body: ReadInput, user=Depends(current_user), db: Session = Depends(get_db)):
    db.execute(
        update(Notification)
        .where(
            Notification.user_id == user.id,
            Notification.id.in_(body.ids),
            Notification.read_at.is_(None),
        )
        .values(read_at=now())
    )
    db.commit()
    return {"ok": True}


@router.post("/notifications/read-all")
def read_all_notifications(user=Depends(current_user), db: Session = Depends(get_db)):
    db.execute(
        update(Notification)
        .where(
            Notification.user_id == user.id,
            Notification.read_at.is_(None),
        )
        .values(read_at=now())
    )
    db.commit()
    return {"ok": True}


@router.get("/tasks-config")
def tasks_config(user=Depends(current_user), db: Session = Depends(get_db)):
    timezone = get_setting(db, "tasks.timezone", "Asia/Seoul")
    ZoneInfo(timezone)
    return {"timezone": timezone}
