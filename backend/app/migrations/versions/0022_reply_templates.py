"""Versioned approved reply templates, separate from legacy quick replies."""
from alembic import op
from sqlalchemy.orm import Session

revision = "0022_templates"
down_revision = "0021"
branch_labels = depends_on = None


def upgrade():
    op.execute("ALTER TABLE quick_replies ADD COLUMN template_code varchar(12) UNIQUE")
    op.execute("""CREATE TABLE quick_reply_revisions (
        reply_id varchar(36) NOT NULL REFERENCES quick_replies(id),
        version integer NOT NULL,
        snapshot jsonb NOT NULL,
        author_id varchar(36) REFERENCES users(id),
        created_at timestamptz NOT NULL,
        PRIMARY KEY (reply_id, version))""")
    from app.services.reply_templates import import_templates
    with Session(bind=op.get_bind(), join_transaction_mode="rollback_only") as session:
        import_templates(session)
        session.commit()


def downgrade():
    op.execute("DROP TABLE quick_reply_revisions")
    op.execute("DELETE FROM quick_replies WHERE template_code IS NOT NULL")
    op.execute("ALTER TABLE quick_replies DROP COLUMN template_code")
