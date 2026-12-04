"""Per-employee mail signature and durable Gmail background work."""
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = depends_on = None


def upgrade():
    op.execute("ALTER TABLE users ADD COLUMN mail_signature text NOT NULL DEFAULT ''")
    op.execute("""CREATE TABLE gmail_jobs (
        channel text NOT NULL, provider_id text NOT NULL, kind text NOT NULL,
        unread boolean, revision bigint NOT NULL DEFAULT 1, attempts integer NOT NULL DEFAULT 0,
        due_at timestamptz NOT NULL DEFAULT now(), lease_until timestamptz, lease_id text,
        last_error text, PRIMARY KEY(channel, provider_id, kind))""")
    op.execute("CREATE INDEX ix_gmail_jobs_due ON gmail_jobs(due_at)")
    op.execute("""CREATE INDEX ix_messages_gmail_provider ON messages
                  (channel_id, (mail_meta->>'provider_id')) WHERE mail_meta IS NOT NULL""")


def downgrade():
    op.drop_index("ix_messages_gmail_provider", table_name="messages")
    op.drop_table("gmail_jobs")
    op.drop_column("users", "mail_signature")
