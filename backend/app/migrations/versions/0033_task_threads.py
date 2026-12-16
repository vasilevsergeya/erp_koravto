"""Threaded task comments, attachments and one reaction per employee."""

from alembic import op

revision = "0033_task_threads"
down_revision = "0032_supplier_onec"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE task_comments
            ADD COLUMN parent_id varchar(36) REFERENCES task_comments(id),
            ADD COLUMN attachment_ids jsonb NOT NULL DEFAULT '[]',
            ADD COLUMN reactions jsonb NOT NULL DEFAULT '{}',
            ADD COLUMN edited_at timestamptz,
            ADD COLUMN deleted_at timestamptz,
            ADD COLUMN version integer NOT NULL DEFAULT 1;
    """)


def downgrade():
    op.execute("""
        ALTER TABLE task_comments DROP COLUMN parent_id, DROP COLUMN attachment_ids,
            DROP COLUMN reactions, DROP COLUMN edited_at, DROP COLUMN deleted_at,
            DROP COLUMN version;
    """)
