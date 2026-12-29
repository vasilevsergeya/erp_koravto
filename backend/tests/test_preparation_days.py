"""Duration updates on active revisions, with no network or model calls."""

import os

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select, text

from app.core.db import SessionLocal
from app.models import QuickReply, QuickReplyRevision
from app.services.sales_script import activate, active, save
from app.services.translations import protect_catalog_values
from app.template_data.editions_0030 import approved_cards as original_cards
from app.template_data.editions_0039 import ORDER_STATUS, approved_cards, revise
from app.template_data.market_replies import _current, _save, market_cards
from app.template_data.order_status import ORDER_STATUS as original_status
from tests.isolated_database import isolated_database

PREVIOUS = "0038_order_status"
RELEASE = "0039_preparation_days"
CODES = {"T01", "T07", "T15", "T31", "T33", "T41", "T55", "T61", "T70", "T77", "order_processing"}
OLD = "5–10 business days"
NEW = "5–15 business days"


def test_current_data_only_changes_the_eleven_periods():
    original = {**original_cards(), **original_status}
    current = {**approved_cards(), **ORDER_STATUS}
    assert set(original) == set(current)
    assert {key for key, card in original.items() if current[key] != card} == CODES
    for key in CODES:
        card = original[key]
        old, new = ("up to 10 business days", "up to 15 business days") if key == "T15" else (OLD, NEW)
        assert card["body"].count(old) == 1
        assert current[key] == {**card, "body": card["body"].replace(old, new)}


def test_preparation_does_not_override_delivery_or_other_periods():
    unchanged = f"Delivery: {OLD}. 2 business days. 4–12 business days."
    assert revise(unchanged, "T01") == unchanged
    assert revise(f"{OLD} after shipment", "T01") == f"{OLD} after shipment"
    assert revise(f"Processing: {OLD}. {unchanged}", "T01") == f"Processing: {NEW}. {unchanged}"
    assert revise("Подготовка 5–10 рабочих дней. Доставка 5–10 рабочих дней.") == (
        "Подготовка 5–15 рабочих дней. Доставка 5–10 рабочих дней."
    )
    assert revise("15–10 business days", "T01") == "15–10 business days"
    assert revise("Custom period", "T15") == "Custom period"


@pytest.mark.parametrize("language,unit,two", [
    ("ru", "рабочих дней", "2 рабочих дня"),
    ("es", "días hábiles", "2 días hábiles"),
    ("ar", "أيام عمل", "2 من أيام العمل"),
])
def test_translation_supports_old_and_current_durations(language, unit, two):
    value = f"https://crdi.online\n\n{OLD}. {NEW}. 2 business days."
    masked, slots = protect_catalog_values(value, "en", language)
    assert "business days" not in masked
    assert list(slots.values()) == [f"5–10 {unit}", f"5–15 {unit}", two]
    masked, slots = protect_catalog_values(ORDER_STATUS["order_processing"]["body"], "en", language)
    assert NEW not in masked and list(slots.values()) == [f"5–15 {unit}"]


@pytest.mark.skipif(os.getenv("CRM_INTEGRATION_TEST") != "1", reason="isolated PostgreSQL")
def test_active_edits_legacy_replies_and_unpublished_scripts_survive_rollback():
    with isolated_database(), SessionLocal() as db:
        cfg = Config("alembic.ini")
        cfg.attributes["connection"] = db.connection()

        command.downgrade(cfg, RELEASE)
        db.expire_all()

        def template(code):
            return db.scalar(select(QuickReply).where(QuickReply.template_code == code))

        assert all(template(k).body == approved_cards()[k]["body"] for k in CODES - {"order_processing"})
        assert market_cards(db)["order_processing"]["body"] == ORDER_STATUS["order_processing"]["body"]
        command.downgrade(cfg, PREVIOUS)
        db.expire_all()

        row = template("T33")
        edited = {**_current(db, row).snapshot, "body": row.body + f"\nDelivery: {OLD}.", "review": "Edited"}
        _save(db, row, edited)
        missing = template("T07")
        _save(db, missing, {**_current(db, missing).snapshot, "body": "Custom period"})
        legacy = QuickReply(title="Legacy", body=f"{OLD} for the parts to arrive at our warehouse")
        db.add(legacy)
        db.flush()
        prior = (row.version, missing.version, legacy.body)
        general = active(db)["general"]["content"]
        general["rules"][16]["rule"] += "."
        activate(db, "general", save(db, "general", general, None), None)
        draft = {**general, "effective_date": "2026-12-27"}
        draft_version = save(db, "general", draft, None)
        special = active(db)["S01"]["content"]
        special["answer"] = "Подготовка 5–10 рабочих дней, доставка 5–10 рабочих дней."
        activate(db, "S01", save(db, "S01", special, None), None)

        for _ in range(2):
            command.upgrade(cfg, RELEASE)
            db.expire_all()
            assert row.version == prior[0] + 1 and missing.version == prior[1]
            assert _current(db, row).snapshot == {**edited, "body": edited["body"].replace(OLD, NEW, 1)}
            assert (legacy.version, legacy.body) == (2, prior[2].replace(OLD, NEW))
            assert db.get(QuickReplyRevision, (legacy.id, 2)) is None
            scripts = active(db)
            assert scripts["general"]["version"] == draft_version + 1
            assert scripts["general"]["content"]["effective_date"] == general["effective_date"]
            for original, updated in zip(general["rules"], scripts["general"]["content"]["rules"], strict=True):
                expected = original["rule"].replace("5–10", "5–15") if original["number"] in (17, 30) else original["rule"]
                assert updated == {**original, "rule": expected}
            assert scripts["S01"]["content"]["answer"] == "Подготовка 5–15 рабочих дней, доставка 5–10 рабочих дней."
            command.downgrade(cfg, PREVIOUS)
            db.expire_all()
            assert _current(db, row).snapshot == edited
            assert (legacy.version, legacy.body) == (1, prior[2])
            assert active(db)["general"]["content"] == general
            assert active(db)["S01"]["content"] == special
            assert db.scalar(text("SELECT content FROM ai_script_revisions WHERE code='general' AND version=:v"),
                             {"v": draft_version}) == draft
