"""Publish catalog, gratitude and paragraph editions in one transaction."""
from alembic import op
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import QuickReply, QuickReplyRevision
from app.template_data.editions_0027 import new_cards, previous_editions

revision = "0027_thanks_paragraphs"
down_revision = "0026_catalog_store"
branch_labels = depends_on = None


def locked_rows(db):
    op.execute("LOCK TABLE quick_replies IN SHARE ROW EXCLUSIVE MODE")
    return {r.template_code: r for r in db.scalars(
        select(QuickReply).where(QuickReply.template_code.is_not(None)))}


def upgrade():
    previous = previous_editions()
    with Session(bind=op.get_bind(), join_transaction_mode="rollback_only") as db:
        rows = locked_rows(db)
        if rows.keys() != previous.keys():
            raise RuntimeError("Ожидались 62 исходных шаблона и свободные коды T64–T69")
        active = {}
        for code, (version, seed) in previous.items():
            row = rows[code]
            snapshot = db.get(QuickReplyRevision, (row.id, row.version)).snapshot
            if row.version != version or row.body != seed["body"] or snapshot["body"] != row.body:
                raise RuntimeError("Отличается исходная редакция " + code)
            active[code] = (version, snapshot)
        for code, card in new_cards(active).items():
            row = rows.get(code) or QuickReply(template_code=code, version=0)
            row.version += 1
            row.title, row.body = card["title"], card["body"]
            db.add(row)
            db.flush()
            db.add(QuickReplyRevision(reply_id=row.id, version=row.version, snapshot=card))
        db.commit()
    op.execute("""UPDATE settings SET value = jsonb_set(value, '{value,auto_prepare_thanks}', 'false')
        WHERE key = 'ai.config' AND NOT is_secret AND NOT ((value->'value') ? 'auto_prepare_thanks')""")


def downgrade():
    previous = previous_editions()
    with Session(bind=op.get_bind(), join_transaction_mode="rollback_only") as db:
        rows = locked_rows(db)
        for code in new_cards(previous):
            row = rows.get(code)
            old_version = previous[code][0] if code in previous else 0
            if not row or row.version != old_version + 1:
                raise RuntimeError("После миграции изменилась редакция " + code)
            db.execute(delete(QuickReplyRevision).where(
                QuickReplyRevision.reply_id == row.id, QuickReplyRevision.version == row.version))
            if old_version:
                saved = db.get(QuickReplyRevision, (row.id, old_version)).snapshot
                row.version, row.title, row.body = old_version, saved["title"], saved["body"]
            else:
                db.delete(row)
        db.commit()
    op.execute("""UPDATE settings SET value = value #- '{value,auto_prepare_thanks}'
        WHERE key = 'ai.config' AND NOT is_secret""")
