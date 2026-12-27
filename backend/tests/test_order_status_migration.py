"""Section 7 defaults, approved status values and reversible reply publication."""

import os

import pytest
from alembic import command
from alembic.config import Config
from pydantic import ValidationError
from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import QuickReply, Setting
from app.services.ai_config import AIConfig
from app.template_data.market_replies import CONFIG_ARCHIVE, bound_codes, market_cards
from app.template_data.order_status import ORDER_STATUS
from tests.isolated_database import isolated_database

PREVIOUS = "0037_order_warnings"
RELEASE = "0038_order_status"
STATUSES = ["Заказ принят", "Ждем товары", "Частично получен"]


def test_unshipped_order_replies_require_explicit_status_selection():
    default = AIConfig()
    assert (default.order_lookup_days, default.order_delay_days) == (90, 14)
    assert not default.order_status_enabled and not default.order_work_statuses
    assert default.tracking_enabled and default.order_warnings_enabled
    with pytest.raises(ValidationError):
        AIConfig(order_status_enabled=True)
    enabled = AIConfig(
        order_status_enabled=True, order_work_statuses=STATUSES,
        tracking_enabled=False, order_warnings_enabled=False,
        order_lookup_days=365, order_delay_days=1,
    )
    assert enabled.order_status_enabled and enabled.order_work_statuses == STATUSES
    assert not enabled.tracking_enabled and not enabled.order_warnings_enabled


@pytest.mark.parametrize("key", ["order_delay_days", "order_lookup_days"])
@pytest.mark.parametrize("value", [0, -1, 366, 1.5, True])
def test_order_days_require_whole_days_within_a_year(key, value):
    with pytest.raises(ValidationError):
        AIConfig.model_validate({key: value})


@pytest.mark.parametrize("status", [
    "Не оплачен", "Ожидаем доплату", "Отменён", "Отменен", "Отмена", "Отменить",
    "На удержании", "Неизвестный статус", "Ждём товары", "Заказ принят ", "Заказ принят",
    "Упакован", "Готов к отправке", "Отправлен", "Доставлен", "",
])
def test_order_statuses_reject_unknown_blocked_and_duplicate_entries(status):
    for enabled in (False, True):
        with pytest.raises(ValidationError):
            AIConfig(order_status_enabled=enabled, order_work_statuses=["Заказ принят", status])


def test_order_status_templates_are_for_verified_facts_only():
    assert list(ORDER_STATUS) == ["order_processing", "order_partial", "order_ready"]
    for key, card in ORDER_STATUS.items():
        assert card["kind"] == "Статус заказа"
        assert card["when"].strip() and card["unless"].strip()
        assert (card["trigger"], card["mode"], card["fact"]) == ("вопрос", "fact", "1С")
        assert card["body"].count("#[ORDER NUMBER]") == 1
        expected = 2 if key == "order_partial" else 0
        assert card["body"].count("• [PART NUMBER] — [DESCRIPTION]") == expected


@pytest.mark.skipif(os.getenv("CRM_INTEGRATION_TEST") != "1", reason="isolated PostgreSQL")
def test_order_status_rollback_and_reapply_preserve_edits_to_older_settings():
    with isolated_database(), SessionLocal() as db:
        cfg = Config("alembic.ini")
        cfg.attributes["connection"] = db.connection()
        archive_key = CONFIG_ARCHIVE + RELEASE

        command.downgrade(cfg, PREVIOUS)
        assert db.get(Setting, archive_key) is None
        original = market_cards(db)
        codes = bound_codes(db)
        highest = max(int(code[1:]) for code in db.scalars(select(QuickReply.template_code)) if code)
        command.upgrade(cfg, RELEASE)
        published = market_cards(db)
        assert set(published) == set(original) | set(ORDER_STATUS)
        assert {k: published[k] for k in original} == original
        bindings = bound_codes(db)
        for offset, (key, card) in enumerate(ORDER_STATUS.items(), start=1):
            code = f"T{highest + offset:02d}"
            assert published[key] == {**card, "version": 1, "code": code}
            assert bindings[code] == key

        config = db.get(Setting, "ai.config")
        if config is None:
            config = Setting(key="ai.config")
            db.add(config)
        selected = {
            "order_lookup_days": 45, "order_delay_days": 10, "order_status_enabled": True,
            "order_work_statuses": ["Ждем товары", "Частично получен"],
        }
        config.value = {"value": {"tracking_enabled": True, "order_warnings_enabled": False, **selected}}
        db.flush()
        command.downgrade(cfg, PREVIOUS)
        db.expire_all()
        assert market_cards(db) == original and bound_codes(db) == codes
        assert config.value == {"value": {"tracking_enabled": True, "order_warnings_enabled": False}}
        assert db.get(Setting, archive_key).value == {"value": selected}

        # A manager changes the T19 switch while the previous release is running.
        config.value = {"value": {"tracking_enabled": False, "order_warnings_enabled": False}}
        db.flush()
        command.upgrade(cfg, RELEASE)
        db.expire_all()
        assert market_cards(db) == published and bound_codes(db) == bindings
        assert db.get(Setting, archive_key) is None
        assert config.value == {
            "value": {"tracking_enabled": False, "order_warnings_enabled": False, **selected}
        }
        restored = AIConfig.model_validate(config.value["value"])
        assert restored.order_status_enabled and restored.order_work_statuses == selected["order_work_statuses"]
