"""Publish approved replies, enable general rule 21 and opt out of mail by default."""

from alembic import op
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import QuickReply, QuickReplyRevision
from app.services.sales_script import General, activate, save
from app.template_data.editions_0027 import new_cards, previous_editions
from app.template_data.editions_0030 import WORD_CHANGES, changes, rule_21

revision = "0030_sales_replies"
down_revision = "0029_checkout_shipping"
branch_labels = depends_on = None


def lock(db):
    db.execute(text("SELECT pg_advisory_xact_lock(734062)"))
    db.execute(text("LOCK TABLE quick_replies,quick_reply_revisions IN SHARE ROW EXCLUSIVE MODE"))
    return {
        r.template_code: r
        for r in db.scalars(select(QuickReply).where(QuickReply.template_code.is_not(None)))
    }


def upgrade():
    seeds = new_cards(previous_editions())
    with Session(bind=op.get_bind(), join_transaction_mode="rollback_only") as db:
        rows = lock(db)
        db.execute(
            text("CREATE TABLE ai_0030_editions(code text PRIMARY KEY, version int NOT NULL)")
        )
        skipped = []
        created = added = 0
        for code, change in changes().items():
            if code == "T16":
                continue
            row = rows.get(code)
            seed = seeds.get(code)
            if seed:
                current = db.get(QuickReplyRevision, (row.id, row.version)) if row else None
                if (
                    not current
                    or current.snapshot["body"] != row.body
                    or not (
                        row.body == seed["body"]
                        if code in WORD_CHANGES
                        else row.body.split() == change["body"].split()
                    )
                ):
                    skipped.append(code)
                    continue
                card = {**current.snapshot, **change}
                created += 1
            else:
                if row:
                    skipped.append(code)
                    continue
                card = change
                row = QuickReply(template_code=code, version=0)
                added += 1
            row.version += 1
            row.title, row.body = card["title"], card["body"]
            db.add(row)
            db.flush()
            db.add(QuickReplyRevision(reply_id=row.id, version=row.version, snapshot=card))
            db.execute(
                text("INSERT INTO ai_0030_editions VALUES (:code,:version)"),
                dict(code=code, version=row.version),
            )
        doc = db.scalar(
            text("SELECT content FROM ai_script_revisions WHERE code='general' AND version=1")
        )
        doc["rules"][20]["rule"] = rule_21()
        doc["effective_date"] = "2026-12-15"
        general = General.model_validate(doc)
        version = save(db, "general", general.model_dump(mode="json"), None, expected=1)
        if version != 2:
            raise RuntimeError("Unexpected general script version")
        activate(db, "general", version, None)
        db.execute(
            text("""UPDATE settings SET value=jsonb_set(value, '{value}',
                    jsonb_build_object('auto_prepare_email', false, 'use_higher_site_price', false)
                    || (value->'value'))
                    WHERE key='ai.config' AND NOT is_secret AND jsonb_typeof(value->'value')='object'""")
        )
        db.commit()
        print(
            f"0030 revisions={created} new={added} skipped={','.join(skipped) or '-'} general={version} rules={len(general.rules)} words={sum(len(r.rule.split()) for r in general.rules)}"
        )


def downgrade():
    with Session(bind=op.get_bind(), join_transaction_mode="rollback_only") as db:
        rows = lock(db)
        if (
            db.scalar(text("SELECT max(version) FROM ai_script_revisions WHERE code='general'"))
            != 2
            or db.scalar(
                text("SELECT count(*) FROM ai_script_events WHERE code='general' AND version=2")
            )
            != 1
            or db.scalar(
                text(
                    "SELECT version FROM ai_script_events WHERE code='general' ORDER BY id DESC LIMIT 1"
                )
            )
            != 2
        ):
            raise RuntimeError("После миграции изменены общие правила")
        for code, version in db.execute(text("SELECT code,version FROM ai_0030_editions")).all():
            row = rows.get(code)
            current = db.get(QuickReplyRevision, (row.id, version)) if row else None
            if (
                not current
                or row.version != version
                or current.snapshot["body"] != row.body
                or current.snapshot["title"] != row.title
            ):
                raise RuntimeError("После миграции изменилась редакция " + code)
            db.delete(current)
            db.flush()
            if version == 1:
                db.delete(row)
            else:
                old = db.get(QuickReplyRevision, (row.id, version - 1)).snapshot
                row.version, row.title, row.body = version - 1, old["title"], old["body"]
        db.execute(text("DROP TABLE ai_0030_editions"))
        db.execute(text("DELETE FROM ai_script_events WHERE code='general' AND version=2"))
        db.execute(text("DELETE FROM ai_script_revisions WHERE code='general' AND version=2"))
        db.execute(
            text("""UPDATE settings SET value=value #- '{value,auto_prepare_email}' #- '{value,use_higher_site_price}'
                      WHERE key='ai.config' AND NOT is_secret""")
        )
        db.commit()
