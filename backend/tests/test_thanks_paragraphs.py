import asyncio
import hashlib
import os
from unittest.mock import AsyncMock, patch

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import SessionLocal
from app.core.settings import put_setting
from app.models import QuickReply, QuickReplyRevision, Setting
from app.services.ai_config import AIConfig
from app.services.draft_assembly import (
    Decision,
    catalog_list_text,
    features,
    select_reply,
    template_reply,
)
from app.services.reply_templates import layout, render
from app.services.sales_drafts import assemble
from app.services.supplier_facts import CatalogAnswer, CatalogKind
from app.services.translation_values import EditCheck, confirm_edits
from app.services.translations import restore_paragraphs
from app.template_data.editions_0027 import new_cards, previous_editions
from tests.isolated_database import isolated_database
from tests.sales_acceptance import CARDS, CASES, ROOT, fixture
from tests.test_sales_script_v32 import decision, output

PREVIOUS = previous_editions()
NEW = new_cards(PREVIOUS)


def test_checksum():
    corpus = "".join(card["body"] for code, card in sorted(NEW.items()) if code <= "T63" and code != "T61").encode()
    assert len(corpus) == 24858
    assert hashlib.sha256(corpus).hexdigest() == "6ff8eea21e23b96d7c1c887817b5371ee98887372eb774afac9ad98bfa6e4d47"


@pytest.mark.parametrize("code", sorted(PREVIOUS.keys() - {"T61", "T62"}))
def test_changes_only_paragraphs(code):
    old, new = PREVIOUS[code][1], NEW[code]
    assert new == {**old, "body": new["body"]}
    assert new["body"].replace("\n\n", "\n") == old["body"]
    assert layout(code, old["body"]) == layout(code, new["body"])
    values = dict(part_no="865112S000", amount="120.50", description="COVER", qty="2", date="2027-01-03",
                  tracking="TRACK01", product_link="https://example.invalid/item", item="engine",
                  dimensions="1 × 2 × 3 cm", order_no="7001", ship_day="today")
    groups = {"T24":[[values]*2], "T39":[[values], [values]*2], "T40":[[values]*2]}.get(code, [])
    before, after = [render(code, c["body"], values, groups, "Synthetic") for c in [old, new]]
    assert after.replace("\n\n", "\n") == before


def test_t61_exact_layout():
    answers = [CatalogAnswer("865112S000", CatalogKind.AVAILABLE, "120.50", "COVER-FR BUMPER"),
               CatalogAnswer("0445110126", CatalogKind.NOT_FOUND),
               CatalogAnswer("921012S000", CatalogKind.UNAVAILABLE, "88.00", "LAMP ASSY-HEAD,LH")]
    assert template_reply(CARDS["T61"], answers, {}, "") == (ROOT / "tests/fixtures/catalog_list_1_5_2.txt").read_text()


@pytest.mark.parametrize("kind", list(CatalogKind))
def test_single_t61_item(kind):
    answer = CatalogAnswer("865112S000", kind, "27.50" if kind.value <= 4 else "")
    body = template_reply(CARDS["T61"], [answer], {}, "")
    assert body.split("\n\n")[2].startswith("• 865112S000")
    assert all("\n" not in p.rstrip("\n") for p in body.split("\n\n")[1:])
    assert ("within 2 business days" in body) == (kind.value >= 3)


def test_list_with_no_matching_followup_phrase():
    assert catalog_list_text(["Hello!", "Thank you."], ["• A", "• B"], []) == "Hello!\n\nThank you.\n\n• A\n• B\n"
    assert template_reply(CARDS["T61"], [], {}, "") == "Hello!\n\nThank you for your inquiry.\n"


def choose(templates, cfg=None, wording="Thanks!", cards=CARDS, **kwargs):
    f = features([dict(kind=kwargs.pop("media", "text"), text=wording)])
    classification = Decision(**decision(templates=templates, **kwargs.pop("classification", {})))
    return select_reply(classification, f, cards, {}, [], {}, "", cfg or AIConfig(), **kwargs)


@pytest.mark.parametrize("codes,review,expected", [
    ([], False, ["T64"]), (["T64","T65"], False, ["T65"]),
    (["T65","T66"], False, ["T65","T66"]), (["T68"], False, ["T53"]),
    (["T53"], True, ["T68"]), (["T68"], True, ["T68"]),
])
def test_thanks_modes(codes, review, expected):
    kwargs = dict(review_sent=review, classification={"no_reply": not codes})
    manual = choose(codes, manual_requested=True, last_reply_was_thanks=True, **kwargs)
    assert manual["templates"] == expected
    assert manual["kind"] == ("template" if len(expected)==1 else "options")
    auto = choose(codes, **kwargs)
    repeat = choose(codes, AIConfig(auto_prepare_thanks=True), last_reply_was_thanks=True, **kwargs)
    for result in [auto, repeat]:
        if expected == ["T53"]:
            assert result["templates"] == expected
        else:
            assert result["kind"] == "no_reply" and result["suggestions"] == expected
    assert choose(codes, AIConfig(auto_prepare_thanks=True), **kwargs)["templates"] == expected


@pytest.mark.parametrize("others,wording,fields,media", [
    (["T41"], "Delivery to Chile?", {}, "text"), ([], "86511-2S000", {}, "text"),
    ([], "Thanks", {"facts":["shipping_cost"]}, "text"), ([], "Thanks", {}, "image"),
    ([], "Thanks", {"prohibitions":[55]}, "text"), ([], "Thanks", {"delay_complaint":True}, "text"),
    ([], "Order #12345", {}, "text"), ([], "Thanks https://example.invalid", {}, "text"),
    ([], "X" * 14 + "123", {}, "text"),
])
def test_thanks_mixed_with_action(others, wording, fields, media):
    args = dict(wording=wording, classification=fields, media=media, manual_requested=True)
    assert choose([*others, "T66"], **args) == choose(others, **args)


def test_group_by_kind_and_no_active_group():
    cards = {**CARDS, "T99": {**CARDS["T65"], "code":"T99"}}
    assert choose(["T99"], cards=cards, manual_requested=True)["templates"] == ["T99"]
    cards = {k:v for k,v in cards.items() if v["kind"] != "Благодарность"}
    assert choose([], cards=cards, manual_requested=True, classification={"no_reply":True})["kind"] == "acknowledge"


def test_empty_block_and_generated_price():
    cfg, ctx, lookup, _ = fixture(CASES[61])
    model = AsyncMock()
    model.response.side_effect = [output(decision(facts=["price"])), output(dict(introduction="Introduction.",
                                availability="Supplier availability.", confirm="Please confirm."))]
    r = asyncio.run(assemble(model, cfg, ctx, lookup=lookup))
    assert r["kind"] == "generate"
    assert r["text"].split("\n\n") == ["Hello!", "Introduction.", "7701200000 — USD 18.74",
                                       "Supplier availability.", "Please confirm."]
    for manual in (True, False):
        r = asyncio.run(assemble(model, cfg, {**ctx, "block":[], "manual_requested":manual}, lookup=lookup))
        assert r["reason"] == "empty_customer_block" and not r["text"]
    assert model.response.await_count == 2


def test_translation_and_edit_paragraphs():
    assert restore_paragraphs("A\nB\n\nC\n\nD", "а\nб\nв\nг") == "а\nб\n\nв\n\nг"
    assert restore_paragraphs("A\nB\n\nC", "а б\nв") == "а б\nв"
    with patch("app.services.ai_config.settings", return_value=AIConfig()):
        for before, after in [("A 23\nB", "A 23\n\nB"), ("A 23\n\nB", "A 23\nB")]:
            confirm_edits(None, EditCheck(), "u", "c", [], after, before)


@pytest.mark.skipif(os.getenv("CRM_INTEGRATION_TEST") != "1", reason="isolated PostgreSQL")
def test_migration_round_trip():
    sql = select(QuickReply.template_code, QuickReply.version, QuickReply.body, QuickReplyRevision.snapshot).join(
        QuickReplyRevision, (QuickReply.id == QuickReplyRevision.reply_id) & (QuickReply.version == QuickReplyRevision.version))
    sql = sql.where(QuickReply.template_code.is_not(None))
    cfg = Config("alembic.ini")
    with isolated_database(), SessionLocal() as isolated, isolated.get_bind().connect() as conn:
        conn.begin()
        cfg.attributes["connection"] = conn
        with Session(bind=conn, join_transaction_mode="rollback_only") as db:
            put_setting(db, "ai.config", AIConfig(auto_prepare_thanks=True).model_dump(mode="json"), is_secret=False, actor=None)
            db.commit()
        command.downgrade(cfg, "0029_checkout_shipping")
        current = list(conn.execute(sql))
        assert len(current) == 68 and all(body == NEW[code]["body"] == snap["body"] for code, _, body, snap in current)
        command.downgrade(cfg, "0026_catalog_store")
        old = conn.scalar(select(Setting.value).where(Setting.key == "ai.config"))["value"]
        assert "auto_prepare_thanks" not in old and AIConfig.model_validate(old).confirm_draft_value_changes
        assert {k:(v,s) for k,v,b,s in conn.execute(sql)} == PREVIOUS
        command.upgrade(cfg, "0029_checkout_shipping")
        assert sorted(conn.execute(sql)) == sorted(current)
        command.downgrade(cfg, "0026_catalog_store")
        with Session(bind=conn, join_transaction_mode="rollback_only") as db:
            row = db.scalar(select(QuickReply).where(QuickReply.template_code == "T01"))
            edited = {**PREVIOUS["T01"][1], "when": "Updated by a manager"}
            row.version += 1
            db.add(QuickReplyRevision(reply_id=row.id, version=row.version, snapshot=edited))
            db.commit()
        command.upgrade(cfg, "0029_checkout_shipping")
        migrated = next(s for code, v, b, s in conn.execute(sql) if code == "T01")
        assert migrated["when"] == edited["when"] and migrated["body"] == NEW["T01"]["body"]
        command.downgrade(cfg, "0026_catalog_store")
        assert next(s for code, v, b, s in conn.execute(sql) if code == "T01") == edited
        command.upgrade(cfg, "0029_checkout_shipping")
        with Session(bind=conn, join_transaction_mode="rollback_only") as db:
            row = db.scalar(select(QuickReply).where(QuickReply.template_code == "T66"))
            row.version += 1
            db.commit()
        with pytest.raises(RuntimeError, match="T66"):
            command.downgrade(cfg, "0026_catalog_store")


@pytest.mark.skipif(os.getenv("CRM_INTEGRATION_TEST") != "1", reason="isolated PostgreSQL")
def test_last_outbound_tracks_sent_edition():
    from datetime import timedelta

    from app.models import AIDraft, Conversation, Message, now, uid
    from app.services.sales_drafts import collect
    from tests.test_bilingual_dialogs import BilingualAcceptance

    setup = BilingualAcceptance("runTest")
    setup.setUp()
    try:
        with SessionLocal() as db:
            conversation = db.get(Conversation, setup.cid)
            draft = db.get(AIDraft, setup.did)
            sent = Message(external_id=uid(), conversation_id=setup.cid, channel_id=conversation.channel_id,
                           direction="out", author_type="manager", body="Synthetic", status="sent")
            db.add(sent)
            db.flush()
            draft.message_id, draft.decision = sent.id, "edited"
            draft.policy = {"kind": "options", "basis": {"templates": {"T65": 1, "T66": 1}}}
            draft.decision_input = {"option_code": "T65"}
            db.flush()
            db.add(Message(external_id=uid(), conversation_id=setup.cid, channel_id=conversation.channel_id, direction="out",
                           author_type="manager", body="https://www.trustpilot.com/review/example.invalid",
                           status="sent", created_at=now()-timedelta(days=40)))
            db.flush()
            ctx = collect(db, conversation, AIConfig())
            assert ctx["review_sent"]
            assert ctx["last_reply_was_thanks"] and not ctx["block"]
            db.add(Message(external_id=uid(), conversation_id=setup.cid, channel_id=conversation.channel_id, direction="out",
                           author_type="manager", body="Unrelated", status="sent", created_at=now()+timedelta(seconds=5)))
            db.flush()
            assert not collect(db, conversation, AIConfig())["last_reply_was_thanks"]
    finally:
        setup.tearDown()
