"""Rehearse publishing and rolling back without touching an existing ERP database."""

import os

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import QuickReply, QuickReplyRevision, Setting
from app.template_data.market_replies import CONFIG_ARCHIVE, MARKET_REPLIES, market_cards
from tests.isolated_database import isolated_database

PREVIOUS = "0035_task_kanban_order"
RELEASE = "0036_market_replies"


def _snapshots(db):
    query = (
        select(QuickReply.template_code, QuickReplyRevision.snapshot)
        .join(QuickReplyRevision)
        .where(QuickReply.version == QuickReplyRevision.version)
    )
    return dict(db.execute(query).all())


def _edit(db, code, **changes):
    row = db.scalar(select(QuickReply).where(QuickReply.template_code == code))
    current = db.get(QuickReplyRevision, (row.id, row.version))
    data = {**current.snapshot, **changes}
    row.title, row.body = data["title"], data["body"]
    row.version += 1
    db.add(QuickReplyRevision(reply_id=row.id, version=row.version, snapshot=data))
    db.flush()


@pytest.mark.skipif(os.getenv("CRM_INTEGRATION_TEST") != "1", reason="isolated PostgreSQL")
def test_market_publication_reuse_and_rollback():
    with isolated_database(), SessionLocal() as db:
        cfg = Config("alembic.ini")
        cfg.attributes["connection"] = db.connection()
        command.downgrade(cfg, PREVIOUS)
        initial = _snapshots(db)
        assert not market_cards(db)

        command.upgrade(cfg, RELEASE)
        cards = market_cards(db)
        assert set(cards) == set(MARKET_REPLIES)
        assert [cards[k]["mode"] for k in MARKET_REPLIES] == ["manual", "manual", "base"]
        highest = max(int(code[1:]) for code in initial if code)
        for offset, (key, card) in enumerate(MARKET_REPLIES.items(), start=1):
            assert cards[key] == {**card, "version": 1, "code": f"T{highest + offset:02d}"}
        published = _snapshots(db)
        assert "Пустая форма" not in published["T32"]["when"]
        assert "T32" not in published["T71"]["unless"]
        for code, old in initial.items():
            assert published[code]["body"] == old["body"]
            if code not in {"T32", "T71"}:
                assert published[code] == old
        command.downgrade(cfg, PREVIOUS)
        assert _snapshots(db) == initial
        assert not market_cards(db)

        # The owner already entered one of the proposed titles, using a different number.
        other_code = f"T{highest + 9}"
        original = {**MARKET_REPLIES["units"], "code": other_code, "body": "Original\n"}
        row = QuickReply(template_code=other_code, title=original["title"], body=original["body"])
        db.add(row)
        db.flush()
        db.add(QuickReplyRevision(reply_id=row.id, version=1, snapshot=original))
        _edit(db, "T32", when="Custom condition")
        _edit(db, "T71", body="Custom greeting\n")
        before = _snapshots(db)
        command.upgrade(cfg, RELEASE)
        db.expire_all()
        after = _snapshots(db)
        assert after["T32"] == before["T32"]
        assert after["T71"]["body"] == before["T71"]["body"]
        assert len(after) == len(before) + 2
        assert market_cards(db)["units"] == {
            **MARKET_REPLIES["units"], "code": other_code, "version": 2
        }
        command.downgrade(cfg, PREVIOUS)
        db.expire_all()
        assert _snapshots(db) == before

        command.upgrade(cfg, RELEASE)
        db.expire_all()
        code = market_cards(db)["market_rhd"]["code"]
        _edit(db, code, title="Changed title", body="Updated\n")
        assert market_cards(db)["market_rhd"]["body"] == "Updated\n"
        _edit(db, code, active=False)
        assert "market_rhd" not in market_cards(db)
        with pytest.raises(RuntimeError, match=code):
            command.downgrade(cfg, PREVIOUS)


@pytest.mark.skipif(os.getenv("CRM_INTEGRATION_TEST") != "1", reason="isolated PostgreSQL")
def test_market_settings_survive_rollback_and_old_version_edits():
    with isolated_database(), SessionLocal() as db:
        cfg = Config("alembic.ini")
        cfg.attributes["connection"] = db.connection()
        archive_key = CONFIG_ARCHIVE + RELEASE

        def rollback_release():
            db.flush()
            command.downgrade(cfg, PREVIOUS)
            db.expire_all()

        def restore():
            db.flush()
            command.upgrade(cfg, RELEASE)
            db.expire_all()
            assert db.get(Setting, archive_key) is None

        # A fresh installation need not contain an explicit AI configuration.
        if row := db.get(Setting, "ai.config"):
            db.delete(row)
        rollback_release()
        assert db.get(Setting, archive_key) is None
        restore()
        assert db.get(Setting, "ai.config") is None
        row = Setting(key="ai.config", value={"value": {}})
        db.add(row)
        rollback_release()
        assert db.get(Setting, archive_key) is None
        restore()
        assert row.value == {"value": {}}

        fields = {
            "market_enabled": False,
            "rhd_countries": ["GB", "IE"],
            "part_groups": [{"key": "custom_1", "title": "Sample", "kind": "rhd",
                             "names": ["TEST"], "prefixes": [], "enabled": False}],
            "unit_names": ["SHORT BLOCK"],
            "unit_prefixes": [],
        }
        for saved in (fields, {"market_enabled": True}):
            row.value = {"value": {"tracking_enabled": True, **saved}}
            rollback_release()
            assert row.value == {"value": {"tracking_enabled": True}}
            assert db.get(Setting, archive_key).value == {"value": saved}
            row.value = {"value": {"tracking_enabled": False}}
            restore()
            assert row.value == {"value": {"tracking_enabled": False, **saved}}
