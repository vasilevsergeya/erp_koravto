"""Catalog stock, checkout snapshots, fulfillment and customer credit (USD cents)."""

from alembic import op

revision = "0026_catalog_store"
down_revision = "0025_catalog_replies"
branch_labels = depends_on = None


def upgrade():
    op.execute("""CREATE TABLE shop_stock (
        number varchar(100), kind varchar(40), mode varchar(12) NOT NULL CHECK(mode IN ('quantity','status')),
        quantity bigint NOT NULL CHECK(quantity >= 0), available boolean NOT NULL, version integer NOT NULL,
        PRIMARY KEY(number,kind))""")
    op.execute("""CREATE TABLE shop_quotes (id varchar(64) PRIMARY KEY, items jsonb NOT NULL,
        address jsonb NOT NULL, options jsonb NOT NULL, expires timestamptz NOT NULL)""")
    op.execute("""CREATE TABLE shop_orders (id varchar(36) PRIMARY KEY, ticket varchar(64) UNIQUE NOT NULL,
        customer_id varchar(36) NOT NULL REFERENCES customers(id), email varchar(254) NOT NULL, address jsonb NOT NULL,
        items jsonb NOT NULL, shipping jsonb NOT NULL, shipments jsonb NOT NULL, total bigint NOT NULL CHECK(total>0),
        credit bigint NOT NULL CHECK(credit BETWEEN 0 AND total), state varchar(24) NOT NULL,
        paypal_id varchar(80) UNIQUE, capture_id varchar(80) UNIQUE, expires timestamptz NOT NULL, created timestamptz NOT NULL)""")
    op.execute("""CREATE TABLE shop_ledger (id varchar(36) PRIMARY KEY, customer_id varchar(36) NOT NULL REFERENCES customers(id),
        order_id varchar(36) REFERENCES shop_orders(id), reference varchar(200) UNIQUE NOT NULL, amount bigint NOT NULL,
        reason varchar(32) NOT NULL, created timestamptz NOT NULL)""")
    op.execute("""CREATE TABLE shop_refunds (id varchar(36) PRIMARY KEY, customer_id varchar(36) NOT NULL REFERENCES customers(id),
        amount bigint NOT NULL CHECK(amount>0), state varchar(16) NOT NULL, payment_reference varchar(160) UNIQUE, created timestamptz NOT NULL)""")
    for table, fields in (
        ("shop_quotes", ["expires"]),
        ("shop_orders", ["customer_id", "state", "created"]),
        ("shop_ledger", ["customer_id"]),
        ("shop_refunds", ["customer_id"]),
    ):
        for field in fields:
            op.create_index(f"ix_{table}_{field}", table, [field])


def downgrade():
    for table in ("shop_refunds", "shop_ledger", "shop_orders", "shop_quotes", "shop_stock"):
        op.drop_table(table)
