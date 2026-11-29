"""Keep abandoned checkout IDs scoped to their storefront."""

from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE shopify_checkouts
        ADD COLUMN project varchar(20) NOT NULL DEFAULT 'fuelparts',
        ADD COLUMN source_hidden boolean NOT NULL DEFAULT false,
        ALTER COLUMN total TYPE numeric USING nullif(total, '')::numeric,
        ALTER COLUMN total DROP NOT NULL
    """)
    op.execute("ALTER TABLE shopify_checkouts DROP CONSTRAINT shopify_checkouts_pkey")
    op.execute("ALTER TABLE shopify_checkouts ADD PRIMARY KEY (project, id)")
    op.execute("""
        INSERT INTO shopify_checkout_sync(shop, phase, next_run)
        VALUES ('korean.parts', 'push', now())
    """)


def downgrade():
    # Avoid silently losing carts or collapsing colliding storefront IDs.
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM shopify_checkouts WHERE project <> 'fuelparts')
        THEN RAISE EXCEPTION 'Archive Korean Parts carts before downgrading'; END IF; END $$""")
    op.execute("DELETE FROM shopify_checkout_sync WHERE shop='korean.parts'")
    op.execute("ALTER TABLE shopify_checkouts DROP CONSTRAINT shopify_checkouts_pkey")
    op.execute("""ALTER TABLE shopify_checkouts ADD PRIMARY KEY(id), DROP COLUMN project,
        DROP COLUMN source_hidden, ALTER COLUMN total TYPE text USING coalesce(total::text, '')""")
    op.execute("ALTER TABLE shopify_checkouts ALTER COLUMN total SET NOT NULL")
