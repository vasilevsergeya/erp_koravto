"""Mail correspondence and mailbox-specific import checkpoints."""
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = depends_on = None


def upgrade():
    op.execute("ALTER TABLE customers DROP CONSTRAINT ck_customer_type")
    op.execute("ALTER TABLE customers ADD CONSTRAINT ck_customer_type CHECK (customer_type IN ('retail','partner','cart'))")
    # Backfill leads created by the cart import. Preserve the manager's explicit type.
    op.execute("""
        UPDATE customers c SET customer_type='cart', version=version+1
        WHERE customer_type='retail' AND merged_into_id IS NULL
        AND EXISTS (SELECT FROM customer_events e WHERE e.customer_id=c.id AND e.action='created'
                    AND e.details->>'source' IN ('shopify','korean_parts'))
        AND NOT EXISTS (SELECT FROM customer_events e WHERE e.customer_id=c.id AND e.action='customer_type')
    """)
    op.execute("ALTER TABLE conversations ALTER COLUMN onec_phone TYPE varchar(254), ALTER COLUMN chat_id TYPE varchar(254)")
    op.execute("ALTER TABLE messages ADD COLUMN mail_meta jsonb")
    op.execute("""
        CREATE TABLE mail_sync (
            channel_id varchar(100) PRIMARY KEY, mailbox varchar(254) NOT NULL,
            checkpoint jsonb NOT NULL, updated_at timestamptz NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE mail_phone_matches (
            conversation_id varchar(36) NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            phone varchar(24) NOT NULL, config varchar(64) NOT NULL,
            PRIMARY KEY(conversation_id, phone)
        )
    """)
    op.execute("CREATE INDEX ix_mail_matches_phone ON mail_phone_matches(phone)")
    op.execute("CREATE INDEX ix_dialog_channel_customer ON conversations(chat_type, customer_id)")


def downgrade():
    op.execute("UPDATE customers SET customer_type='retail' WHERE customer_type='cart'")
    op.execute("ALTER TABLE customers DROP CONSTRAINT ck_customer_type")
    op.execute("ALTER TABLE customers ADD CONSTRAINT ck_customer_type CHECK (customer_type IN ('retail','partner'))")
    op.drop_index("ix_dialog_channel_customer", table_name="conversations")
    op.drop_table("mail_phone_matches")
    op.drop_table("mail_sync")
    op.drop_column("messages", "mail_meta")
    op.execute("ALTER TABLE conversations ALTER COLUMN onec_phone TYPE varchar(100), ALTER COLUMN chat_id TYPE varchar(200)")
