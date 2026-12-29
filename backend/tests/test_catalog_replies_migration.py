import os

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import SessionLocal
from app.core.settings import put_setting
from app.models import Setting
from app.services.ai_config import AIConfig
from tests.isolated_database import isolated_database


@pytest.mark.skipif(os.getenv("CRM_INTEGRATION_TEST") != "1", reason="requires isolated PostgreSQL")
def test_downgrade_removes_only_draft_confirmation_setting():
    saved = AIConfig(confirm_draft_value_changes=False, monthly_limit=137).model_dump(mode="json")
    with isolated_database(), SessionLocal() as isolated, isolated.get_bind().connect() as connection:
        connection.begin()  # Closing the connection rolls back both settings and schema changes.
        with Session(bind=connection, join_transaction_mode="rollback_only") as db:
            put_setting(db, "ai.config", saved, is_secret=False, actor=None)
            db.commit()

        stored = select(Setting.value).where(Setting.key == "ai.config")
        assert connection.scalar(stored) == {"value": saved}

        cfg = Config("alembic.ini")
        cfg.attributes["connection"] = connection
        command.downgrade(cfg, "0024_first_language")

        expected = saved.copy()
        del expected["confirm_draft_value_changes"]
        del expected["auto_prepare_thanks"]
        del expected["auto_prepare_email"]
        del expected["use_higher_site_price"]
        # A 0024 installation cannot parse 0036 fields. They must be preserved in the
        # rollback archive, not silently discarded or fed to the previous AIConfig.
        archived = {key: expected.pop(key) for key in (
            "market_enabled", "rhd_countries", "part_groups", "unit_names", "unit_prefixes",
        )}
        assert connection.scalar(select(Setting.value).where(
            Setting.key == "ai.config_rollback.0036_market_replies"
        )) == {"value": archived}
        enabled = expected.pop("order_warnings_enabled")
        assert connection.scalar(select(Setting.value).where(
            Setting.key == "ai.config_rollback.0037_order_warnings"
        )) == {"value": {"order_warnings_enabled": enabled}}
        status = {key: expected.pop(key) for key in (
            "order_lookup_days", "order_delay_days", "order_status_enabled", "order_work_statuses",
        )}
        assert connection.scalar(select(Setting.value).where(
            Setting.key == "ai.config_rollback.0038_order_status"
        )) == {"value": status}
        reply_safety = {key: expected.pop(key) for key in (
            "confirm_service_text", "cyrillic_countries", "fedex_tracking_link", "ems_tracking_link",
        )}
        assert connection.scalar(select(Setting.value).where(
            Setting.key == "ai.config_rollback.0040_reply_safety"
        )) == {"value": reply_safety}
        assert connection.scalar(stored) == {"value": expected}
