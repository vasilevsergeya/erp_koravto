"""Publish two event templates and keep a durable, per-invoice draft ledger."""

from alembic import op
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.template_data.market_replies import migrate_config, publish, unpublish
from app.template_data.order_warnings import ORDER_WARNINGS

revision = "0037_order_warnings"
down_revision = "0036_market_replies"
branch_labels = depends_on = None
CONFIG_KEYS = {"order_warnings_enabled"}
ARCHIVE = "order_warnings_0037_archive"


def upgrade():
    connection = op.get_bind()
    if connection.scalar(text("SELECT to_regclass(:name) IS NOT NULL"), {"name": ARCHIVE}):
        op.rename_table(ARCHIVE, "order_warnings")
    else:
        op.execute("""
            CREATE TABLE order_warnings (
                id varchar(36) PRIMARY KEY,
                number text NOT NULL DEFAULT '',
                conversation_id varchar(36) REFERENCES conversations(id) ON DELETE SET NULL,
                body text NOT NULL DEFAULT '',
                basis jsonb NOT NULL DEFAULT '{}',
                decision varchar(20) NOT NULL DEFAULT 'seen',
                created_at timestamptz NOT NULL DEFAULT now(),
                expires_at timestamptz,
                message_id varchar(36) REFERENCES messages(id) ON DELETE SET NULL,
                decided_at timestamptz,
                decided_by varchar(36) REFERENCES users(id) ON DELETE SET NULL,
                decision_input jsonb NOT NULL DEFAULT '{}'
            )
        """)
        op.create_index(
            "ix_order_warnings_conversation_decision", "order_warnings",
            ["conversation_id", "decision"],
        )
    with Session(bind=connection, join_transaction_mode="rollback_only") as db:
        publish(db, revision, ORDER_WARNINGS)
        migrate_config(db, revision, CONFIG_KEYS, restore=True)
        db.commit()


def downgrade():
    connection = op.get_bind()
    op.execute("LOCK TABLE order_warnings IN ACCESS EXCLUSIVE MODE")
    with Session(bind=connection, join_transaction_mode="rollback_only") as db:
        db.execute(text("DELETE FROM settings WHERE key='ops.order_warnings.poll'"))
        unpublish(db, revision)
        migrate_config(db, revision, CONFIG_KEYS, restore=False)
        db.commit()
    # Preserve decisions and seen IDs on rollback, including a rejected or already sent draft.
    if connection.scalar(text("SELECT EXISTS (SELECT 1 FROM order_warnings)")):
        op.rename_table("order_warnings", ARCHIVE)
    else:
        op.drop_table("order_warnings")
