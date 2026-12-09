"""Publish catalog, gratitude and paragraph editions in one transaction."""
from alembic import op
from sqlalchemy import delete, select, text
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
        # Remember exactly which editions were published, including any earlier
        # manager edits to fields other than the approved body.
        op.execute("""CREATE TABLE ai_0027_template_editions (
            code varchar(12) PRIMARY KEY, version integer NOT NULL)""")
        active = {}
        for code, (_, seed) in previous.items():
            row = rows[code]
            snapshot = db.get(QuickReplyRevision, (row.id, row.version)).snapshot
            if ((code in ("T61", "T62") and row.version != 1)
                    or row.body != seed["body"] or snapshot["body"] != row.body):
                raise RuntimeError("Отличается исходная редакция " + code)
            active[code] = (row.version, snapshot)
        for code, card in new_cards(active).items():
            row = rows.get(code) or QuickReply(template_code=code, version=0)
            row.version += 1
            row.title, row.body = card["title"], card["body"]
            db.add(row)
            db.flush()
            db.add(QuickReplyRevision(reply_id=row.id, version=row.version, snapshot=card))
            db.execute(text("INSERT INTO ai_0027_template_editions (code,version) VALUES (:code,:version)"),
                       {"code": code, "version": row.version})
        db.commit()
    op.execute("""UPDATE settings SET value = jsonb_set(value, '{value,auto_prepare_thanks}', 'false')
        WHERE key = 'ai.config' AND NOT is_secret AND NOT ((value->'value') ? 'auto_prepare_thanks')""")


def downgrade():
    with Session(bind=op.get_bind(), join_transaction_mode="rollback_only") as db:
        rows = locked_rows(db)
        installed = db.execute(text("SELECT code,version FROM ai_0027_template_editions")).all()
        for code, version in installed:
            row = rows.get(code)
            old_version = version - 1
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
    op.execute("DROP TABLE ai_0027_template_editions")
    op.execute("""UPDATE settings SET value = value #- '{value,auto_prepare_thanks}'
        WHERE key = 'ai.config' AND NOT is_secret""")
