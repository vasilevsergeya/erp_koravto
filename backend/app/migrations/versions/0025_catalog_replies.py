"""Publish owner decisions 26–28 while preserving the previous editions."""

import json
from pathlib import Path

from alembic import op
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import QuickReply, QuickReplyRevision

revision = "0025_catalog_replies"
down_revision = "0024_first_language"
branch_labels = depends_on = None

PREVIOUS = {"T34": 2, "T59": 2, "T60": 1, "T61": 0, "T62": 0, "T63": 0}


def locked_rows(db):
    op.execute("LOCK TABLE quick_replies IN SHARE ROW EXCLUSIVE MODE")
    rows = db.scalars(select(QuickReply).where(QuickReply.template_code.is_not(None)))
    return {r.template_code: r for r in rows}


def upgrade():
    data = Path(__file__).resolve().parents[2] / "template_data" / "replies_decisions_26_28.json"
    with Session(bind=op.get_bind(), join_transaction_mode="rollback_only") as db:
        rows = locked_rows(db)
        if len(rows) != 59 or any(getattr(rows.get(k), "version", 0) != v for k, v in PREVIOUS.items()):
            raise RuntimeError("Ожидались 59 шаблонов, T34/2, T59/2, T60/1 и свободные коды T61–T63")
        for card in json.loads(data.read_text()):
            code = card["code"]
            row = rows.get(code) or QuickReply(template_code=code)
            row.version, row.title, row.body = PREVIOUS[code] + 1, card["title"], card["body"]
            db.add(row)
            db.flush()
            db.add(QuickReplyRevision(reply_id=row.id, version=row.version, snapshot=card))
        db.commit()


def downgrade():
    with Session(bind=op.get_bind(), join_transaction_mode="rollback_only") as db:
        rows = locked_rows(db)
        for code, previous in PREVIOUS.items():
            row = rows.get(code)
            if not row or row.version != previous + 1:
                raise RuntimeError("После миграции изменилась редакция " + code)
            db.execute(delete(QuickReplyRevision).where(
                QuickReplyRevision.reply_id == row.id, QuickReplyRevision.version == row.version
            ))
            if previous:
                saved = db.get(QuickReplyRevision, (row.id, previous)).snapshot
                row.version, row.title, row.body = previous, saved["title"], saved["body"]
            else:
                db.delete(row)
        db.commit()
    op.execute("""UPDATE settings SET value = value #- '{value,confirm_draft_value_changes}'
        WHERE key = 'ai.config' AND NOT is_secret""")
