"""One immutable EMS test packet per version of a 1C invoice and printable data."""

from alembic import op

revision = "0028_ems_documents"
down_revision = "0027_thanks_paragraphs"
branch_labels = depends_on = None


def upgrade():
    op.execute("""CREATE TABLE ems_documents (
        id varchar(36) PRIMARY KEY,
        invoice_id varchar(36) NOT NULL,
        fingerprint varchar(64) UNIQUE NOT NULL,
        mode varchar(10) NOT NULL CHECK (mode IN ('preview','dev')),
        state varchar(16) NOT NULL CHECK (state IN ('requesting','rejected','uncertain','saving','ready')),
        snapshot text NOT NULL,
        receipt jsonb NOT NULL,
        created_at timestamptz NOT NULL,
        updated_at timestamptz NOT NULL,
        storage_key varchar(160) NOT NULL,
        error varchar(100) NOT NULL
    )""")
    op.create_index("ix_ems_documents_invoice_id", "ems_documents", ["invoice_id", "created_at"])


def downgrade():
    op.drop_table("ems_documents")
