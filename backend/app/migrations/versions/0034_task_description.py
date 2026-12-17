"""Rich task descriptions and one reaction per employee. Keep original text for search."""

from alembic import op

revision = "0034_task_description"
down_revision = "0033_task_threads"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE tasks
            ADD COLUMN description_doc jsonb,
            ADD COLUMN description_reactions jsonb NOT NULL DEFAULT '{}'
    """)


def downgrade():
    op.execute("ALTER TABLE tasks DROP COLUMN description_doc, DROP COLUMN description_reactions")
