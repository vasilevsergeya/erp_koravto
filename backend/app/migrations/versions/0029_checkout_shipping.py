"""Store a quoted delivery charge separately from the checkout total."""

import sqlalchemy as sa
from alembic import op

revision = "0029_checkout_shipping"
down_revision = "0028_ems_documents"
branch_labels = depends_on = None


def upgrade():
    op.add_column("shopify_checkouts", sa.Column("shipping_amount", sa.Numeric(), nullable=True))


def downgrade():
    op.drop_column("shopify_checkouts", "shipping_amount")
