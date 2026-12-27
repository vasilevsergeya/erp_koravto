"""Publish warehouse preparation estimates from the live reply and script revisions."""

from alembic import op
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import AuditEvent, QuickReply, Setting
from app.services.sales_script import General, Situation, activate, active, save
from app.template_data.editions_0039 import revise, revised_script
from app.template_data.market_replies import (
    PREFIX,
    _current,
    _lock,
    _save,
    bound_codes,
    unpublish,
)

revision = "0039_preparation_days"
down_revision = "0038_order_status"
branch_labels = depends_on = None

LATEST = text("SELECT max(version) FROM ai_script_revisions WHERE code=:code")
EVENT = text("SELECT max(id) FROM ai_script_events WHERE code=:code")


def lock(db):
    db.execute(text("SELECT pg_advisory_xact_lock(734062)"))
    _lock(db)


def upgrade():
    with Session(bind=op.get_bind(), join_transaction_mode="rollback_only") as db:
        lock(db)
        bindings = bound_codes(db)
        edits, legacy = [], []
        for row in db.scalars(select(QuickReply)):
            key = bindings.get(row.template_code, row.template_code)
            spans = []
            body = revise(row.body, key, spans=spans)
            if body == row.body:
                continue
            if row.template_code is None:
                # The separate quick reply editor increments version without creating
                # template revisions. Keep only the changed spans for rollback.
                row.body, row.version = body, row.version + 1
                db.add(AuditEvent(action="quick_reply.updated", target=row.id))
                legacy.append(dict(id=row.id, version=row.version, spans=spans))
            else:
                current = _current(db, row).snapshot
                edits.append(_save(db, row, {**current, "body": body}))

        scripts = []
        for code, live in active(db).items():
            document = revised_script(code, live["content"])
            if document == live["content"]:
                continue
            (General if code == "general" else Situation).model_validate(document)
            # The latest saved version can be an unrelated, unpublished draft.
            last = db.scalar(LATEST, {"code": code})
            version = save(db, code, document, None, expected=last)
            activate(db, code, version, None)
            scripts.append(dict(code=code, version=version, created=version > last,
                                event=db.scalar(EVENT, {"code": code})))

        # Reuse the reply editor's rollback pins, without rebinding order_processing.
        pins = {"value": {}, "edits": edits, "legacy": legacy, "scripts": scripts}
        db.add(Setting(key=PREFIX + revision, value=pins))
        db.commit()


def downgrade():
    with Session(bind=op.get_bind(), join_transaction_mode="rollback_only") as db:
        lock(db)
        record = db.get(Setting, PREFIX + revision)
        for pin in record.value["legacy"]:
            row = db.get(QuickReply, pin["id"])
            if not row or row.template_code is not None or row.version != pin["version"]:
                raise RuntimeError("Quick reply changed since migration")
            for start, old, new in sorted(pin["spans"], reverse=True):
                if not row.body.startswith(new, start):
                    raise RuntimeError("Quick reply no longer matches migration")
                row.body = row.body[:start] + old + row.body[start + len(new):]
            row.version -= 1
            db.add(AuditEvent(action="quick_reply.updated", target=row.id))
        for pin in record.value["scripts"]:
            if db.scalar(LATEST, pin) != pin["version"] or db.scalar(EVENT, pin) != pin["event"]:
                raise RuntimeError("Script changed since migration: " + pin["code"])
            db.execute(text("DELETE FROM ai_script_events WHERE id=:event"), pin)
            if pin["created"]:
                db.execute(text("DELETE FROM ai_script_revisions WHERE code=:code AND version=:version"), pin)
        unpublish(db, revision)
        db.commit()
