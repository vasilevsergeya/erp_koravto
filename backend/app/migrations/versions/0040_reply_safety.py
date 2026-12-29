"""Publish shipment details, linked lists and the manual Wazzup reply."""
from alembic import op
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import QuickReply, Setting
from app.services.reply_templates import layout
from app.template_data.editions_0040 import T88, revise
from app.template_data.market_replies import (
    PREFIX,
    _current,
    _lock,
    _save,
    migrate_config,
    unpublish,
)

revision = "0040_reply_safety"
down_revision = "0039_preparation_days"
branch_labels = depends_on = None
KEYS = {"confirm_service_text", "cyrillic_countries", "fedex_tracking_link", "ems_tracking_link"}


def upgrade():
    with Session(bind=op.get_bind(), join_transaction_mode="rollback_only") as db:
        _lock(db)
        rows = {r.template_code: r for r in db.scalars(select(QuickReply).where(
            QuickReply.template_code.in_(("T19", "T61", "T88"))
        ))}
        if set(rows) != {"T19", "T61"} or rows["T61"].version != 4:
            raise RuntimeError("Expected T19, T61/4 and an unused T88")
        edits = []
        for code, row in rows.items():
            snapshot = revise(_current(db, row).snapshot)
            layout(code, snapshot["body"])
            edits.append(_save(db, row, snapshot))
        # Reserve T86 and T87 for the next migration. T88 stays manual, outside classifier bindings.
        edits.append(_save(db, QuickReply(template_code="T88", version=0), T88))
        db.add(Setting(key=PREFIX + revision, value={"value": {}, "edits": edits}))
        migrate_config(db, revision, KEYS, restore=True)
        db.commit()


def downgrade():
    with Session(bind=op.get_bind(), join_transaction_mode="rollback_only") as db:
        unpublish(db, revision)
        migrate_config(db, revision, KEYS, restore=False)
        db.commit()
