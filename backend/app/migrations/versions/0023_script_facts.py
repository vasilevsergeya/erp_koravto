"""Approved script, budget reservations and fact-backed reply cards for step two."""

import json

from alembic import op
from sqlalchemy import select
from sqlalchemy.orm import Session

revision = "0023_script_facts"
down_revision = "0022_templates"
branch_labels = depends_on = None


def upgrade():
    op.execute("""DO $$ BEGIN
        LOCK TABLE quick_replies IN SHARE ROW EXCLUSIVE MODE;
        IF (SELECT count(*) FROM quick_replies WHERE template_code IS NOT NULL) <> 58
            OR (SELECT count(*) FROM quick_replies WHERE template_code IN ('T34','T59') AND version=1) <> 2
            OR EXISTS (SELECT FROM quick_replies WHERE template_code='T60') THEN
            RAISE EXCEPTION 'step_2_template_precondition';
        END IF;
    END $$""")
    # Keep only values that this migration overrides. Preserve shared settings
    # (including subsequent administrator edits) when downgrading.
    op.execute("""CREATE TABLE ai_script_previous_models AS
        SELECT coalesce(jsonb_object_agg(entry.key,entry.value),'{}'::jsonb) AS config
        FROM settings s CROSS JOIN LATERAL jsonb_each(s.value->'value') entry
        WHERE s.key='ai.config' AND NOT s.is_secret AND entry.key IN ('model','classifier','rates')""")
    op.execute("""CREATE TABLE ai_script_revisions (
        code varchar(40) NOT NULL, version integer NOT NULL, content jsonb NOT NULL,
        created_by varchar(36) REFERENCES users(id), created_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY(code, version))""")
    op.execute("""CREATE TABLE ai_script_events (
        id bigserial PRIMARY KEY, code varchar(40) NOT NULL, version integer NOT NULL,
        action varchar(12) NOT NULL CHECK(action IN ('activate','disable')),
        actor varchar(36) REFERENCES users(id), created_at timestamptz NOT NULL DEFAULT now(),
        FOREIGN KEY(code,version) REFERENCES ai_script_revisions(code,version))""")
    op.execute("""CREATE TABLE ai_script_conflicts (
        left_code varchar(40) NOT NULL, left_version integer NOT NULL,
        right_code varchar(40) NOT NULL, right_version integer NOT NULL,
        resolved boolean NOT NULL DEFAULT false, changed_by varchar(36) REFERENCES users(id),
        changed_at timestamptz NOT NULL DEFAULT now(),
        CHECK(left_code < right_code), PRIMARY KEY(left_code,left_version,right_code,right_version),
        FOREIGN KEY(left_code,left_version) REFERENCES ai_script_revisions(code,version),
        FOREIGN KEY(right_code,right_version) REFERENCES ai_script_revisions(code,version))""")
    op.execute("""CREATE TABLE ai_budget_reservations (
        id varchar(36) PRIMARY KEY, month date NOT NULL, amount numeric(14,8) NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now())""")
    op.execute("ALTER TABLE conversations ADD COLUMN human_reason varchar(100) NOT NULL DEFAULT ''")
    from app.models import QuickReply, QuickReplyRevision, Setting
    from app.services.reply_templates import SEED
    from app.services.sales_script import initial_script

    with Session(bind=op.get_bind(), join_transaction_mode="rollback_only") as db:
        cfg = db.get(Setting, "ai.config")
        if cfg and not cfg.is_secret:
            values = dict(cfg.value["value"])
            values.update(
                model="gpt-6-luna",
                classifier="gpt-6-luna",
                translation_model="gpt-6-luna",
                summary_model="gpt-6-luna",
            )
            values["rates"] = {**values.get("rates", {}), "gpt-6-luna": [0.10, 0.50]}
            cfg.value = {"value": values}
        initial_script(db)
        for record in json.loads(SEED.with_name("replies_v32_changes.json").read_text()):
            row = db.scalar(
                select(QuickReply)
                .where(QuickReply.template_code == record["code"])
                .with_for_update()
            )
            if row is None:
                row = QuickReply(
                    template_code=record["code"],
                    version=1,
                    title=record["title"],
                    body=record["body"],
                )
                db.add(row)
                db.flush()
            else:
                previous = db.get(QuickReplyRevision, (row.id, row.version))
                if previous.snapshot == record:
                    continue
                if row.version != 1 or record["code"] == "T60":
                    raise RuntimeError("reply_template_revision_conflict:" + record["code"])
                row.version += 1
                row.title, row.body = record["title"], record["body"]
            db.add(QuickReplyRevision(reply_id=row.id, version=row.version, snapshot=record))
        db.commit()


def downgrade():
    from sqlalchemy import delete

    from app.models import QuickReply, QuickReplyRevision

    with Session(bind=op.get_bind(), join_transaction_mode="rollback_only") as db:
        for code in ("T34", "T59", "T60"):
            row = db.scalar(select(QuickReply).where(QuickReply.template_code == code))
            if row.version != (1 if code == "T60" else 2):
                raise RuntimeError("reply_template_revision_conflict:" + code)
            db.execute(
                delete(QuickReplyRevision).where(
                    QuickReplyRevision.reply_id == row.id, QuickReplyRevision.version == row.version
                )
            )
            if code == "T60":
                db.delete(row)
            else:
                old = db.get(QuickReplyRevision, (row.id, 1)).snapshot
                row.version, row.title, row.body = 1, old["title"], old["body"]
        db.commit()
    op.execute("ALTER TABLE conversations DROP COLUMN human_reason")
    # The former config forbids unknown keys, including defaults saved by the new form.
    op.execute("""UPDATE settings SET value=jsonb_set(value,'{value}',
        ((value->'value') - ARRAY['translation_model','summary_model','catalog_year_limit',
          'catalog_price_limit','catalog_ttl_hours','tracking_enabled','model','classifier','rates'])
        || COALESCE((SELECT config FROM ai_script_previous_models),'{}'::jsonb))
        WHERE key='ai.config' AND NOT is_secret""")
    op.drop_table("ai_script_previous_models")
    op.drop_table("ai_budget_reservations")
    op.drop_table("ai_script_conflicts")
    op.drop_table("ai_script_events")
    op.drop_table("ai_script_revisions")
