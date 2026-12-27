"""Publish the first three keyed replies and align the empty-form card hints."""

from alembic import op
from sqlalchemy.orm import Session

from app.template_data.editions_0030 import changes
from app.template_data.market_replies import MARKET_REPLIES, migrate_config, publish, unpublish

revision = "0036_market_replies"
down_revision = "0035_task_kanban_order"
branch_labels = depends_on = None
CONFIG_KEYS = {"market_enabled", "rhd_countries", "part_groups", "unit_names", "unit_prefixes"}


def upgrade():
    old = changes()
    # Only update the exact old guidance. Leave edited guidance and all bodies intact.
    edits = {
        "T32": ("when", old["T32"]["when"], "Запрос детали без VIN и без номера детали."),
        "T71": (
            "unless",
            old["T71"]["unless"],
            "В этом или в предыдущих неотвеченных сообщениях клиента есть вопрос или просьба. "
            "Пустая форма с сайта korean.parts — T72.",
        ),
    }
    with Session(bind=op.get_bind(), join_transaction_mode="rollback_only") as db:
        publish(db, revision, MARKET_REPLIES, edits)
        migrate_config(db, revision, CONFIG_KEYS, restore=True)
        db.commit()


def downgrade():
    with Session(bind=op.get_bind(), join_transaction_mode="rollback_only") as db:
        unpublish(db, revision)
        migrate_config(db, revision, CONFIG_KEYS, restore=False)
        db.commit()
