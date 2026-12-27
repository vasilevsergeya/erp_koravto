"""Rehearse 0037 on a disposable database. No live 1C or message transport."""

import os

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, select, text
from sqlalchemy.dialects.postgresql import insert

from app.core.db import SessionLocal
from app.models import OrderWarning, QuickReply, Setting, now, uid
from app.services.ai_config import AIConfig
from app.template_data.market_replies import CONFIG_ARCHIVE, market_cards
from app.template_data.order_warnings import ORDER_WARNINGS
from tests.isolated_database import isolated_database

PREVIOUS = "0036_market_replies"
RELEASE = "0037_order_warnings"


def test_order_warnings_have_a_separate_default_switch():
    assert AIConfig(market_enabled=False).order_warnings_enabled
    assert AIConfig(order_warnings_enabled=False).market_enabled
    assert "inbound_id" not in OrderWarning.__table__.columns
    assert list(ORDER_WARNINGS) == ["order_warning_market", "order_warning_rhd"]
    for card in ORDER_WARNINGS.values():
        assert (card["trigger"], card["mode"], card["fact"]) == ("событие", "fact", "1С")
        assert card["body"].count("• [PART NUMBER] — [DESCRIPTION]") == 1
        assert card["body"].count("#[ORDER NUMBER]") == 1


@pytest.mark.skipif(os.getenv("CRM_INTEGRATION_TEST") != "1", reason="isolated PostgreSQL")
def test_order_warning_rollback_preserves_settings_and_ledger():
    with isolated_database(), SessionLocal() as db:
        cfg = Config("alembic.ini")
        conn = db.connection()
        cfg.attributes["connection"] = conn

        command.downgrade(cfg, PREVIOUS)
        assert not inspect(conn).has_table("order_warnings")
        original = market_cards(db)
        highest = max(int(code[1:]) for code in db.scalars(select(QuickReply.template_code)) if code)
        command.upgrade(cfg, RELEASE)
        cards = market_cards(db)
        assert set(cards) == set(original) | set(ORDER_WARNINGS)
        for offset, (key, card) in enumerate(ORDER_WARNINGS.items(), start=1):
            assert cards[key] == {**card, "version": 1, "code": f"T{highest + offset:02d}"}
        indexes = inspect(conn).get_indexes("order_warnings")
        assert any(i["column_names"] == ["conversation_id", "decision"] for i in indexes)
        seen, declined = uid(), uid()
        conn.execute(text("INSERT INTO order_warnings (id) VALUES (:id)"), {"id": seen})
        baseline = db.get(OrderWarning, seen)
        assert baseline.decision == "seen" and baseline.number == "" and baseline.body == ""
        assert baseline.basis == {} and baseline.decision_input == {}
        assert baseline.created_at.tzinfo and not baseline.conversation_id and not baseline.message_id

        db.add(OrderWarning(
            id=declined, number="TEST", decision="rejected", decided_at=now(),
            basis={"kinds": ["rhd"]}, decision_input={"reason": "test"},
        ))
        config = db.get(Setting, "ai.config")
        if config is None:
            config = Setting(key="ai.config")
            db.add(config)
        config.value = {"value": {"order_warnings_enabled": False, "market_enabled": True}}
        db.flush()

        command.downgrade(cfg, PREVIOUS)
        db.expire_all()
        assert not inspect(conn).has_table("order_warnings")
        assert market_cards(db) == original
        assert config.value == {"value": {"market_enabled": True}}
        assert db.get(Setting, CONFIG_ARCHIVE + RELEASE).value == {
            "value": {"order_warnings_enabled": False}
        }
        config.value = {"value": {"market_enabled": False}}
        db.flush()
        command.upgrade(cfg, RELEASE)
        db.expire_all()
        assert config.value == {"value": {"order_warnings_enabled": False, "market_enabled": False}}
        assert db.get(Setting, CONFIG_ARCHIVE + RELEASE) is None
        restored = db.get(OrderWarning, declined)
        assert restored.decision == "rejected" and restored.basis == {"kinds": ["rhd"]}
        assert restored.decision_input == {"reason": "test"} and restored.decided_at.tzinfo
        assert db.get(OrderWarning, seen).decision == "seen"
        duplicate = insert(OrderWarning).values(id=declined).on_conflict_do_nothing()
        assert db.scalar(duplicate.returning(OrderWarning.id)) is None
