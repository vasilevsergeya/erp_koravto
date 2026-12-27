"""Publish three fact-based replies for questions about unshipped orders."""

from alembic import op
from sqlalchemy.orm import Session

from app.template_data.market_replies import migrate_config, publish, unpublish
from app.template_data.order_status import ORDER_STATUS

revision = "0038_order_status"
down_revision = "0037_order_warnings"
branch_labels = depends_on = None
CONFIG_KEYS = {"order_lookup_days", "order_delay_days", "order_status_enabled", "order_work_statuses"}


def upgrade():
    with Session(bind=op.get_bind(), join_transaction_mode="rollback_only") as db:
        publish(db, revision, ORDER_STATUS)
        migrate_config(db, revision, CONFIG_KEYS, restore=True)
        db.commit()


def downgrade():
    with Session(bind=op.get_bind(), join_transaction_mode="rollback_only") as db:
        unpublish(db, revision)
        migrate_config(db, revision, CONFIG_KEYS, restore=False)
        db.commit()
