"""Import Fuelparts abandoned checkouts and persist pagination across restarts."""

from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE shopify_checkouts (
            id bigint PRIMARY KEY, customer_id varchar(36) REFERENCES customers(id),
            shopify_customer_id text NOT NULL, name text NOT NULL, buyer text NOT NULL,
            email text NOT NULL, phone text NOT NULL, country varchar(2) NOT NULL,
            match_state varchar(20) NOT NULL, total text NOT NULL, currency text NOT NULL,
            items jsonb NOT NULL, created_at timestamptz NOT NULL, updated_at timestamptz NOT NULL,
            completed_at timestamptz, closed_at timestamptz
        )
    """)
    op.execute("CREATE INDEX ix_shopify_checkouts_customer_id ON shopify_checkouts(customer_id)")
    op.execute(
        "CREATE INDEX ix_shopify_checkouts_created ON shopify_checkouts(created_at DESC, id DESC)"
    )
    op.execute("""
        CREATE TABLE shopify_checkout_sync (
            shop text PRIMARY KEY, phase varchar(8) NOT NULL, cursor text, window_end timestamptz,
            synced_through timestamptz, next_run timestamptz NOT NULL, error text
        )
    """)
    op.execute("""
        INSERT INTO shopify_checkout_sync(shop, phase, next_run)
        VALUES ('fuelparts.myshopify.com', 'open', now())
    """)


def downgrade():
    op.drop_table("shopify_checkouts")
    op.drop_table("shopify_checkout_sync")
