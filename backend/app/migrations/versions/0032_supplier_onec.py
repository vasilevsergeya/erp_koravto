"""Keep supplier identity across 1C renames and allow namesakes."""

from alembic import op

revision = "0032_supplier_onec"
down_revision = "0031_procurement"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE supply_supplier ADD COLUMN onec_id uuid UNIQUE;
        DROP INDEX supply_supplier_name;
        CREATE UNIQUE INDEX supply_supplier_name ON supply_supplier (lower(name))
            WHERE onec_id IS NULL;
    """)


def downgrade():
    # Keep every linked request intact even when suppliers have identical names.
    op.execute("""
        UPDATE supply_supplier SET name = name || ' [' || onec_id::text || ']'
            WHERE onec_id IS NOT NULL;
        DROP INDEX supply_supplier_name;
        CREATE UNIQUE INDEX supply_supplier_name ON supply_supplier (lower(name));
        ALTER TABLE supply_supplier DROP COLUMN onec_id;
    """)
