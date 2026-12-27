import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    case,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.vector import Vector


def uid() -> str:
    return str(uuid.uuid4())


def now() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    display_name: Mapped[str | None] = mapped_column(String(100))

    @property
    def name(self) -> str:
        return self.display_name or self.email.partition("@")[0]

    mail_signature: Mapped[str] = mapped_column(Text, default="", server_default="")
    password_hash: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(String(20), default="admin")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=True)
    manager_language: Mapped[str] = mapped_column(String(20), default="en")
    summary_language: Mapped[str | None] = mapped_column(String(20))
    notification_prefs: Mapped[dict] = mapped_column(JSONB, default=dict)
    telegram_chat_id: Mapped[str | None] = mapped_column(String(30))
    totp_secret: Mapped[str | None] = mapped_column(Text)
    totp_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    totp_counter: Mapped[int] = mapped_column(BigInteger, default=-1)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    access_version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class LoginSession(Base):
    __tablename__ = "sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    csrf_token: Mapped[str] = mapped_column(String(64))
    second_factor_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    pending_totp_secret: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[dict] = mapped_column(JSONB)
    is_secret: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class AuditEvent(Base):
    __tablename__ = "audit_events"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(80))
    target: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)


class Board(Base):
    __tablename__ = "boards"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    position: Mapped[int] = mapped_column(Integer)
    statuses: Mapped[list] = mapped_column(JSONB)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)


class WebhookEvent(Base):
    __tablename__ = "webhook_events"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    payload: Mapped[dict] = mapped_column(JSONB)
    state: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(String(100))
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        UniqueConstraint("channel_id", "chat_id", name="uq_conversation_channel_chat"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    customer_id: Mapped[str | None] = mapped_column(ForeignKey("customers.id"), index=True)
    customer_identity_id: Mapped[str | None] = mapped_column(ForeignKey("customer_identities.id"))
    channel_id: Mapped[str] = mapped_column(String(100))
    chat_id: Mapped[str] = mapped_column(String(254))
    chat_type: Mapped[str] = mapped_column(String(40), default="whatsapp")
    name: Mapped[str] = mapped_column(String(200), default="")
    phone: Mapped[str] = mapped_column(String(100), default="")
    state: Mapped[str] = mapped_column(String(30), default="waiting_us")
    assignee_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    needs_human: Mapped[bool] = mapped_column(Boolean, default=False)
    human_reason: Mapped[str] = mapped_column(String(100), default="")
    ai_mode: Mapped[str] = mapped_column(String(20), default="default")
    order_numbers: Mapped[list] = mapped_column(JSONB, default=list)
    onec_clients: Mapped[list] = mapped_column(JSONB, default=list)
    onec_phone: Mapped[str] = mapped_column(String(254), default="")
    onec_config: Mapped[str] = mapped_column(String(64), default="")
    onec_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    onec_attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    onec_next_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    onec_error: Mapped[str | None] = mapped_column(String(40))
    unread_count: Mapped[int] = mapped_column(Integer, default=0)
    inbound_seq: Mapped[int] = mapped_column(Integer, default=0)
    answered_seq: Mapped[int] = mapped_column(Integer, default=0)
    task_updated: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)


class MailSync(Base):
    __tablename__ = "mail_sync"
    channel_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    mailbox: Mapped[str] = mapped_column(String(254))
    checkpoint: Mapped[dict] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class MailPhoneMatch(Base):
    __tablename__ = "mail_phone_matches"
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True)
    phone: Mapped[str] = mapped_column(String(24), primary_key=True)
    config: Mapped[str] = mapped_column(String(64))


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("channel_id", "external_id", name="uq_message_channel_external"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    channel_id: Mapped[str] = mapped_column(String(100))
    mail_meta: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    external_id: Mapped[str] = mapped_column(String(100), index=True)
    direction: Mapped[str] = mapped_column(String(8))
    author_type: Mapped[str] = mapped_column(String(40))
    body: Mapped[str] = mapped_column(Text, default="")
    kind: Mapped[str] = mapped_column(String(40), default="text")
    status: Mapped[str] = mapped_column(String(40), default="inbound")
    edited: Mapped[bool] = mapped_column(Boolean, default=False)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    history: Mapped[list] = mapped_column(JSONB, default=list)
    attachment_id: Mapped[str | None] = mapped_column(ForeignKey("attachments.id"))
    author_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    quoted_message_id: Mapped[str | None] = mapped_column(ForeignKey("messages.id"))
    quoted_text: Mapped[str] = mapped_column(Text, default="")
    version: Mapped[int] = mapped_column(Integer, default=1)
    inbound_seq: Mapped[int | None] = mapped_column(Integer)
    reply_through_seq: Mapped[int | None] = mapped_column(Integer)
    reply_acknowledged: Mapped[bool] = mapped_column(Boolean, default=False)
    task_id: Mapped[str | None] = mapped_column(ForeignKey("tasks.id"))
    delivery_body: Mapped[str | None] = mapped_column(Text)
    client_choice_source: Mapped[str | None] = mapped_column(String(20))
    delivery_source_language: Mapped[str] = mapped_column(String(20), default="")
    delivery_target_language: Mapped[str] = mapped_column(String(20), default="")
    is_private_note: Mapped[bool] = mapped_column(Boolean, default=False)
    error_code: Mapped[str | None] = mapped_column(String(100))
    send_attempts: Mapped[int] = mapped_column(Integer, default=0)
    send_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provider_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)

    @hybrid_property
    def timeline_at(self):
        if self.direction == "out":
            return self.provider_at or self.sent_at or self.created_at
        return self.created_at

    @timeline_at.inplace.expression
    @classmethod
    def _timeline_expression(cls):
        return case(
            (cls.direction == "out", func.coalesce(cls.provider_at, cls.sent_at, cls.created_at)),
            else_=cls.created_at,
        )


class Attachment(Base):
    __tablename__ = "attachments"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    storage_key: Mapped[str] = mapped_column(String(100))
    backend: Mapped[str] = mapped_column(String(10))
    filename: Mapped[str] = mapped_column(String(200))
    size: Mapped[int] = mapped_column(Integer)
    uploaded_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    mime: Mapped[str] = mapped_column(String(100), default="application/octet-stream")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class DeliveryReceipt(Base):
    __tablename__ = "delivery_receipts"
    external_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    status: Mapped[str] = mapped_column(String(40))
    error_code: Mapped[str | None] = mapped_column(String(100))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class TaskType(Base):
    __tablename__ = "task_types"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Task(Base):
    __tablename__ = "tasks"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    number: Mapped[int] = mapped_column(BigInteger, Identity(start=1001), unique=True)
    client_id: Mapped[str] = mapped_column(String(36), unique=True)
    board_id: Mapped[str] = mapped_column(ForeignKey("boards.id"), index=True)
    status_id: Mapped[str] = mapped_column(String(36), index=True)
    kanban_rank: Mapped[int] = mapped_column(BigInteger, Identity())
    type_id: Mapped[str] = mapped_column(ForeignKey("task_types.id"))
    title: Mapped[str] = mapped_column(String(250))
    description: Mapped[str] = mapped_column(Text, default="")
    description_doc: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    description_reactions: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    priority: Mapped[str] = mapped_column(String(20), default="normal")
    author_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    assignee_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), index=True)
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    due_date_only: Mapped[bool] = mapped_column(Boolean, default=False)
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("conversations.id"), index=True)
    customer_id: Mapped[str | None] = mapped_column(ForeignKey("customers.id"), index=True)
    order_no: Mapped[str] = mapped_column(String(100), default="")
    part_no: Mapped[str] = mapped_column(String(100), default="")
    quantity: Mapped[int | None] = mapped_column(Integer)
    labels: Mapped[list] = mapped_column(JSONB, default=list)
    watchers: Mapped[list] = mapped_column(JSONB, default=list)
    attachment_ids: Mapped[list] = mapped_column(JSONB, default=list)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TaskComment(Base):
    __tablename__ = "task_comments"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    author_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    parent_id: Mapped[str | None] = mapped_column(ForeignKey("task_comments.id"))
    attachment_ids: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    reactions: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    body: Mapped[str] = mapped_column(Text)
    mentions: Mapped[list] = mapped_column(JSONB, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class TaskHistory(Base):
    __tablename__ = "task_history"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    changes: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict] = mapped_column(JSONB)
    dedupe_key: Mapped[str | None] = mapped_column(String(180), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Customer(Base):
    __tablename__ = "customers"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(200), default="")
    name_manual: Mapped[bool] = mapped_column(Boolean, default=False)
    language: Mapped[str] = mapped_column(String(20), default="en")
    language_origin: Mapped[str] = mapped_column(String(12), default="default")
    incoming_translation_auto: Mapped[bool] = mapped_column(Boolean, default=True)
    translate_incoming: Mapped[bool] = mapped_column(Boolean, default=False)
    translate_outgoing: Mapped[bool] = mapped_column(Boolean, default=False)
    translation_client_language: Mapped[str] = mapped_column(String(20), default="auto")
    translation_manager_language: Mapped[str] = mapped_column(String(20), default="ru")
    order_count: Mapped[int | None] = mapped_column(Integer)
    order_config: Mapped[str | None] = mapped_column(String(64))
    customer_type: Mapped[str] = mapped_column(String(8), default="retail", server_default="retail")
    segment: Mapped[str] = mapped_column(String(20), default="")
    country: Mapped[str] = mapped_column(String(2), default="")
    tags: Mapped[list] = mapped_column(JSONB, default=list)
    order_numbers: Mapped[list] = mapped_column(JSONB, default=list)
    default_owner_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    merged_into_id: Mapped[str | None] = mapped_column(ForeignKey("customers.id"), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)


class CustomerAvatar(Base):
    __tablename__ = "customer_avatars"
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), primary_key=True)
    source: Mapped[str] = mapped_column(Text)
    photo: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    mime: Mapped[str | None] = mapped_column(String(24))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class CustomerProfileNote(Base):
    __tablename__ = "customer_profile_notes"
    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    author_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    body: Mapped[str] = mapped_column(String(2000))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class CustomerNumber(Base):
    __tablename__ = "customer_numbers"
    number: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)


class CustomerIdentity(Base):
    __tablename__ = "customer_identities"
    __table_args__ = (UniqueConstraint("type", "value", name="uq_customer_identity"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    type: Mapped[str] = mapped_column(String(30))
    value: Mapped[str] = mapped_column(String(500))
    source: Mapped[str] = mapped_column(String(30), default="user")
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class CustomerNote(Base):
    __tablename__ = "customer_notes"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    client_id: Mapped[str] = mapped_column(String(36), unique=True)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    author_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class CustomerEvent(Base):
    __tablename__ = "customer_events"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    actor_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(40))
    details: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class OrderWarning(Base):
    """One event per 1C invoice UUID, independent of the current incoming message."""

    __tablename__ = "order_warnings"
    __table_args__ = (
        Index("ix_order_warnings_conversation_decision", "conversation_id", "decision"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    number: Mapped[str] = mapped_column(Text, default="", server_default="")
    conversation_id: Mapped[str | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL")
    )
    body: Mapped[str] = mapped_column(Text, default="", server_default="")
    basis: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    decision: Mapped[str] = mapped_column(String(20), default="seen", server_default="seen")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now, server_default=func.now()
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    message_id: Mapped[str | None] = mapped_column(ForeignKey("messages.id", ondelete="SET NULL"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    decision_input: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")


class AIDraft(Base):
    __tablename__ = "ai_drafts"
    __table_args__ = (UniqueConstraint("inbound_id", "generation", name="uq_ai_generation"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"), index=True)
    inbound_id: Mapped[str] = mapped_column(ForeignKey("messages.id"), index=True)
    generation: Mapped[int] = mapped_column(Integer, default=1)
    state: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    decision: Mapped[str] = mapped_column(String(20), default="pending")
    intent: Mapped[str] = mapped_column(String(40), default="other")
    language: Mapped[str] = mapped_column(String(20), default="")
    entities: Mapped[dict] = mapped_column(JSONB, default=dict)
    tool_calls: Mapped[list] = mapped_column(JSONB, default=list)
    policy: Mapped[dict] = mapped_column(JSONB, default=dict)
    body: Mapped[str] = mapped_column(Text, default="")
    manager_language: Mapped[str] = mapped_column(String(20), default="en")
    manager_versions: Mapped[dict] = mapped_column(JSONB, default=dict)
    final_manager_text: Mapped[str] = mapped_column(Text, default="")
    final_language: Mapped[str] = mapped_column(String(20), default="")
    decision_input: Mapped[dict] = mapped_column(JSONB, default=dict)
    final_text: Mapped[str] = mapped_column(Text, default="")
    reason: Mapped[str] = mapped_column(Text, default="")
    rejection_category: Mapped[str] = mapped_column(String(20), default="")
    mode: Mapped[str] = mapped_column(String(20), default="draft")
    source_hash: Mapped[str] = mapped_column(String(64), default="")
    prompt_id: Mapped[str | None] = mapped_column(String(36))
    message_id: Mapped[str | None] = mapped_column(ForeignKey("messages.id"))
    decided_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    auto_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class AIPrompt(Base):
    __tablename__ = "ai_prompts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    body: Mapped[str] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    active: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class AIUsage(Base):
    __tablename__ = "ai_usage"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    draft_id: Mapped[str | None] = mapped_column(ForeignKey("ai_drafts.id"), index=True)
    model: Mapped[str] = mapped_column(String(100))
    purpose: Mapped[str] = mapped_column(String(20))
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Numeric(14, 8), default=0)
    error: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)


class ApprovedExample(Base):
    __tablename__ = "approved_examples"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    draft_id: Mapped[str] = mapped_column(ForeignKey("ai_drafts.id"), unique=True)
    intent: Mapped[str] = mapped_column(String(40))
    language: Mapped[str] = mapped_column(String(20))
    question: Mapped[str] = mapped_column(Text)
    reply: Mapped[str] = mapped_column(Text)
    manager_reply: Mapped[str] = mapped_column(Text, default="")
    manager_language: Mapped[str] = mapped_column(String(20), default="en")
    embedding: Mapped[list | None] = mapped_column(Vector())
    embedding_model: Mapped[str] = mapped_column(String(100), default="")
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class NotificationDelivery(Base):
    __tablename__ = "notification_deliveries"
    __table_args__ = (
        UniqueConstraint("notification_id", "channel", name="uq_notification_channel"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    notification_id: Mapped[str] = mapped_column(ForeignKey("notifications.id"), index=True)
    channel: Mapped[str] = mapped_column(String(20))
    state: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(String(80))
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UserAccessToken(Base):
    __tablename__ = "user_access_tokens"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class QuickReply(Base):
    __tablename__ = "quick_replies"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    template_code: Mapped[str | None] = mapped_column(String(12), unique=True)
    title: Mapped[str] = mapped_column(String(100))
    body: Mapped[str] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, default=1)


class QuickReplyRevision(Base):
    __tablename__ = "quick_reply_revisions"
    reply_id: Mapped[str] = mapped_column(ForeignKey("quick_replies.id"), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    snapshot: Mapped[dict] = mapped_column(JSONB)
    author_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class IntegrationHealth(Base):
    __tablename__ = "integration_health"
    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    details: Mapped[dict] = mapped_column(JSONB, default=dict)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class MessageHidden(Base):
    __tablename__ = "message_hidden"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    message_id: Mapped[str] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True
    )


class MessageAction(Base):
    __tablename__ = "message_actions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    message_id: Mapped[str] = mapped_column(ForeignKey("messages.id"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(10))
    body: Mapped[str] = mapped_column(Text, default="")
    version: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(20), default="queued")
    error: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MessageTranslation(Base):
    __tablename__ = "message_translations"
    __table_args__ = (
        UniqueConstraint("message_id", "revision", "source_language", "target_language"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    message_id: Mapped[str] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), index=True
    )
    revision: Mapped[int] = mapped_column(Integer)
    source_language: Mapped[str] = mapped_column(String(20))
    target_language: Mapped[str] = mapped_column(String(20))
    original: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text, default="")
    state: Mapped[str] = mapped_column(String(20), default="pending")
    error: Mapped[str | None] = mapped_column(String(100))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class CustomerOneCLink(Base):
    __tablename__ = "customer_onec_links"
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), primary_key=True)
    config: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    lookup_phone: Mapped[str] = mapped_column(String(20))
    excluded: Mapped[bool] = mapped_column(Boolean, default=False)
    snapshot: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    next_check: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ShopifyCheckout(Base):
    __tablename__ = "shopify_checkouts"
    project: Mapped[str] = mapped_column(String(20), primary_key=True, default="fuelparts", server_default="fuelparts")
    source_hidden: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    customer_id: Mapped[str | None] = mapped_column(ForeignKey("customers.id"), index=True)
    shopify_customer_id: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    buyer: Mapped[str] = mapped_column(Text)
    email: Mapped[str] = mapped_column(Text)
    phone: Mapped[str] = mapped_column(Text)
    country: Mapped[str] = mapped_column(String(2))
    match_state: Mapped[str] = mapped_column(String(20))
    total: Mapped[Decimal | None] = mapped_column(Numeric)
    shipping_amount: Mapped[Decimal | None] = mapped_column(Numeric)
    currency: Mapped[str] = mapped_column(Text)
    items: Mapped[list] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ShopifySync(Base):
    __tablename__ = "shopify_checkout_sync"
    shop: Mapped[str] = mapped_column(Text, primary_key=True)
    phase: Mapped[str] = mapped_column(String(8))
    cursor: Mapped[str | None] = mapped_column(Text)
    window_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    synced_through: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_run: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)


class EmsDocument(Base):
    __tablename__ = "ems_documents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    invoice_id: Mapped[str] = mapped_column(String(36))
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True)
    mode: Mapped[str] = mapped_column(String(10))
    state: Mapped[str] = mapped_column(String(16))
    snapshot: Mapped[str] = mapped_column(Text)
    receipt: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)
    storage_key: Mapped[str] = mapped_column(String(160), default="")
    error: Mapped[str] = mapped_column(String(100), default="")
