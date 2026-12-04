"""Preserve existing customer languages and record the first live text once."""

from alembic import op

revision = "0024_first_language"
down_revision = "0023_script_facts"
branch_labels = depends_on = None


def upgrade():
    op.execute("ALTER TABLE messages ADD COLUMN client_choice_source varchar(20)")
    op.execute(
        "ALTER TABLE customers ADD COLUMN language_origin varchar(12) NOT NULL DEFAULT 'default'"
    )
    op.execute("UPDATE customers SET language_origin='existing' WHERE trim(language)<>''")
    op.execute("UPDATE customers SET language='en' WHERE trim(language)=''")
    op.execute("ALTER TABLE customers ALTER COLUMN language SET DEFAULT 'en'")
    op.execute(
        "ALTER TABLE customers ADD CONSTRAINT ck_customer_language_present CHECK(trim(language)<>'')"
    )


def downgrade():
    op.drop_column("messages", "client_choice_source")
    op.execute("ALTER TABLE customers DROP CONSTRAINT ck_customer_language_present")
    op.execute("UPDATE customers SET language='' WHERE language_origin='default'")
    op.execute("ALTER TABLE customers ALTER COLUMN language SET DEFAULT ''")
    op.drop_column("customers", "language_origin")
