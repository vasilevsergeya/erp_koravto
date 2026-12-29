"""Publish T86 and T87 and enable T09 in the sales classifier."""

from alembic import op
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import QuickReply, Setting
from app.template_data.editions_0041 import NEW_CARDS
from app.template_data.market_replies import PREFIX, _current, _lock, _save, unpublish

revision = "0041_selection"
down_revision = "0040_reply_safety"
branch_labels = depends_on = None


def upgrade():
    with Session(bind=op.get_bind(), join_transaction_mode="rollback_only") as db:
        _lock(db)
        rows = {r.template_code: r for r in db.scalars(select(QuickReply))}
        edits = []
        photo = rows["T09"]
        current = _current(db, photo).snapshot
        if current["mode"] != "base":
            edits.append(_save(db, photo, {**current, "mode": "base"}))
        for code, data in NEW_CARDS.items():
            if code in rows:
                raise RuntimeError(f"Template code already in use: {code}")
            edits.append(_save(db, QuickReply(template_code=code, version=0), data))
        # Pin versions for rollback but leave them visible to the classifier.
        db.add(Setting(key=PREFIX + revision, value={"value": {}, "edits": edits}))
        db.commit()


def downgrade():
    with Session(bind=op.get_bind(), join_transaction_mode="rollback_only") as db:
        unpublish(db, revision)
        db.commit()
