"""Shared suppliers, purchase requests and allocation history."""

from alembic import op

revision = "0031_procurement"
down_revision = "0030_sales_replies"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE supply_defaults (
            id int PRIMARY KEY CHECK (id = 1),
            buyer text NOT NULL, phone text NOT NULL
        );
        CREATE TABLE supply_supplier (
            id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            version int NOT NULL DEFAULT 1,
            name text NOT NULL, details jsonb NOT NULL
        );
        CREATE UNIQUE INDEX supply_supplier_name ON supply_supplier (lower(name));
        CREATE TABLE supply_request (
            id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            version int NOT NULL DEFAULT 1,
            supplier_id int NOT NULL REFERENCES supply_supplier,
            stage text NOT NULL CHECK (stage IN ('draft','sent','cancelled')),
            day date NOT NULL, due date NOT NULL, owner text NOT NULL,
            header jsonb NOT NULL, author text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            sent_at timestamptz
        );
        CREATE INDEX supply_by_supplier ON supply_request(supplier_id, id);
        CREATE TABLE supply_line (
            id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            request_id int NOT NULL REFERENCES supply_request,
            invoice uuid NOT NULL, number text NOT NULL,
            part text NOT NULL, kind text NOT NULL, name text NOT NULL,
            price bigint, asked int NOT NULL CHECK (asked > 0),
            promised int NOT NULL DEFAULT 0 CHECK (promised >= 0),
            refused int NOT NULL DEFAULT 0 CHECK (refused >= 0),
            received int NOT NULL DEFAULT 0 CHECK (received BETWEEN 0 AND promised),
            CHECK (promised + refused <= asked),
            UNIQUE(request_id, invoice, part, kind)
        );
        CREATE INDEX supply_by_invoice ON supply_line(invoice, part, kind);
        CREATE TABLE supply_event (
            id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            request_id int NOT NULL REFERENCES supply_request,
            actor text NOT NULL, action text NOT NULL, data jsonb NOT NULL,
            logged_at timestamptz NOT NULL DEFAULT now()
        );
    """)


def downgrade():
    op.execute(
        "DROP TABLE supply_event, supply_line, supply_request, supply_supplier, supply_defaults"
    )
