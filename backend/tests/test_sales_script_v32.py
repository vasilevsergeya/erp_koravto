import asyncio
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select, text

from app.api.ai import describe
from app.core.db import SessionLocal
from app.integrations.openai import AIError
from app.models import (
    AIDraft,
    AIUsage,
    Conversation,
    Message,
    Notification,
    QuickReply,
    QuickReplyRevision,
    User,
    now,
    uid,
)
from app.services.ai_budget import reserve, settle
from app.services.ai_config import AIConfig
from app.services.draft_assembly import verified_order
from app.services.sales_drafts import assemble
from app.services.sales_script import General, Situation, activate, active, save
from app.services.supplier_facts import CatalogKind, outcome
from app.services.translation_values import changed
from tests import test_bilingual_dialogs as bilingual
from tests.sales_acceptance import CARDS, CASES, SCRIPT, fixture
from tests.synthetic_mail import mailbox_id


def output(data):
    return [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(data)}]}]


def decision(**kwargs):
    return dict(
        dict(
            topics=1,
            templates=[],
            rules=[],
            prohibitions=[],
            facts=[],
            parts=[],
            language="en",
            price_request="none",
            orders=[],
            no_reply=False,
            delay_complaint=False,
            uncovered_topic="",
        ),
        **kwargs,
    )


def test_rule_word_boundaries():
    fields = dict(SCRIPT["situations"]["S02"])
    for k in ("answer", "avoid", "scope", "reason"):
        fields[k] = "one"
    fields["situation"] = " ".join(["word"] * 96)
    Situation(**fields)
    with pytest.raises(ValidationError):
        Situation(**{**fields, "situation": fields["situation"] + " word"})
    rules = [{**r, "rule": "one"} for r in SCRIPT["general"]]
    rules[0]["rule"] = " ".join(["one"] * (1200 - 65))
    General(rules=rules, effective_date="2026-12-04")
    rules[0]["rule"] += " word"
    with pytest.raises(ValidationError):
        General(rules=rules, effective_date="2026-12-04")


@pytest.mark.parametrize(
    "bad",
    [
        {"invalid": True},
        decision(templates=["T999"]),
        decision(rules=["S99"]),
        decision(no_reply="true"),
    ],
)
def test_one_retry_only_for_invalid_classification(bad):
    model = AsyncMock()
    model.response.return_value = output(bad)
    cfg, ctx, lookup, queries = fixture(CASES[0])
    result = asyncio.run(assemble(model, cfg, ctx, lookup=lookup))
    assert result["kind"] == "human" and result["reason"] == "invalid_classification"
    assert model.response.await_count == 2 and queries == []
    assert all(c.kwargs["purpose"] == "classification" for c in model.response.await_args_list)


@pytest.mark.parametrize(
    "a,b",
    [
        ("USD 20 and USD 40", "USD 40 и USD 20"),
        ("20.00 USD", "20 USD"),
        ("-10%", "10%"),
        ("https://example.invalid/a", "https://example.invalid/b"),
        ("AB1234", "AB1235"),
        ("Order #1007", "Заказ #1008"),
        ("USD 10.00", "EUR 10.00"),
        ("2 and 2", "2"),
    ],
)
def test_translation_rejects_altered_values(a, b):
    assert changed(a, b)


def test_translated_decimal_and_currency_position():
    assert not changed("Price: USD 27.50", "Цена: 27,50 USD")


@pytest.mark.parametrize(
    "i,code",
    [
        (36, "T34"),
        (37, "T60"),
        (39, "T62"),
        (55, "T59"),
        (56, "T59"),
        (58, "T33"),
        (59, "T33"),
        (63, "T62"),
        (64, "T63"),
    ],
)
def test_verified_catalog_and_no_generation(i, code):
    cfg, ctx, lookup, queries = fixture(CASES[i - 1])
    model = AsyncMock()
    model.response.return_value = output(
        decision(facts=["price"] if i != 59 else [], templates=[])
    )
    result = asyncio.run(assemble(model, cfg, ctx, lookup=lookup))
    assert len(queries) == 1 and model.response.await_count == 1
    assert result["kind"] == ("template" if code else "human")
    if code:
        assert set(result["basis"]["templates"]) == {code}
    if i == 58:
        assert "43.75" in result["text"] and "41.20" not in result["text"]
    if code in ("T60", "T59"):
        assert result["manager_note"] == "Mobis ответил: в каталоге есть, у дилеров нет. Запросите поставщиков: " + queries[0]
    if code == "T62":
        facts = result["basis"]["facts"]
        assert {"Mobis", "Renault", "MOBS"} == {f["source"] for f in facts}
        assert any(f["kind"] == "found" and f["value"] == (i == 63) for f in facts)


def test_threshold_dotted_number_and_wrong_order():
    old = {
        "number": "97133L1100",
        "mobis": {
            "price": {"state": "ok", "usd": "299.99"},
            "stores": {"state": "ok", "available": False},
        },
        "mobs_catalog": {"found": True, "year": 2012},
    }
    assert outcome(old, 2012, 300).kind == CatalogKind.UNAVAILABLE
    assert outcome({"number": "12.345", "renault": {"state": "not_found"}}, 2012, 300).kind == CatalogKind.NOT_FOUND
    assert (
        verified_order(
            {
                "status": "matched",
                "clients": [
                    {"orders": [{"number": "AA1", "number_1c": "222", "shipping_number": "X"}]}
                ],
            },
            ["222"],
        )[0]
        == {}
    )
    snapshot = {
        "status": "matched",
        "clients": [
            {
                "orders": [
                    {
                        "number": "111",
                        "number_1c": "222",
                        "sales_channel_number": "333",
                        "project": "fuelparts",
                        "shipping_number": "TRACK-A",
                    }
                ]
            }
        ],
    }
    assert (
        verified_order(snapshot, [], wording="1C order #222 fuelparts")[0]["tracking"] == "TRACK-A"
    )
    assert not verified_order(snapshot, [], wording="sales channel #222")[0]
    assert not verified_order(snapshot, ["111"], wording="korean.parts order #111")[0]
    assert verified_order({"status": "multiple"}, ["1"])[0] == {}


@pytest.mark.parametrize("year", [None, ""])
def test_empty_local_year_keeps_membership(tmp_path, monkeypatch, year):
    import sqlite3

    from app.services import parts_pricing

    catalog = tmp_path / "catalog.sqlite"
    with sqlite3.connect(catalog) as db:
        db.execute(
            "CREATE TABLE articles(part_number, nomenclature_type, newest_year, extra_markup_krw)"
        )
        db.execute("INSERT INTO articles VALUES ('PART1','MOBS',?,0)", (year,))
    monkeypatch.setattr(parts_pricing, "CATALOG", catalog)
    local = parts_pricing.catalog_articles("PART1")
    assert local == {"MOBS": {"year": None, "markup": 0}}
    assert parts_pricing.catalog_articles("PART2") == {}
    local = {"year": local["MOBS"]["year"], "found": True}
    price = {"state": "ok", "usd": "12.50"}
    fact = {
        "number": "PART1",
        "mobs_catalog": local,
        "renault": {"state": "not_found"},
        "mobis": {"price": price, "stores": {"state": "ok", "available": False}},
    }
    assert outcome(fact, 2012, 300).kind == CatalogKind.CHECK_STOCK
    price["usd"] = None
    assert outcome(fact, 2012, 300).kind == CatalogKind.NOT_FOUND


def test_translation_value_types_and_word_order():
    assert not changed("Заказ № 401, 25 долларов и 5 процентов.", "5% and $25 for order #401.")
    assert not changed("USD 9, срок 6 дней.", "6-day lead time, USD 9.")
    assert not changed("5-digit number", "5-значный номер")
    assert changed("25 долларов и 5 процентов", "25% and $5")


@pytest.mark.parametrize(
    "classification",
    [decision(facts=["price", "supplier_availability"]), decision(templates=["T36"], facts=["compatibility"])],
)
def test_part_inquiry_without_an_identifier_requests_one(classification):
    cfg, ctx, lookup, queries = fixture(CASES[0])
    model = AsyncMock()
    model.response.return_value = output(classification)
    result = asyncio.run(assemble(model, cfg, ctx, lookup=lookup))
    assert result["kind"] == "template" and set(result["basis"]["templates"]) == {"T32"}
    assert queries == []


def test_partial_number_for_named_vehicle_never_reaches_generation():
    cfg, ctx, lookup, queries = fixture(CASES[17])
    model = AsyncMock()
    model.response.return_value = output(decision())
    result = asyncio.run(assemble(model, cfg, ctx, lookup=lookup))
    assert result["kind"] == "template" and set(result["basis"]["templates"]) == {"T35"}
    assert queries == []


def test_missing_catalog_never_confirms_warehouse():
    cfg, ctx, lookup, _ = fixture(CASES[59])
    model = AsyncMock()
    model.response.return_value = output(
        decision(templates=[], facts=["price", "supplier_availability"])
    )
    result = asyncio.run(assemble(model, cfg, ctx, lookup=lookup))
    assert set(result["basis"]["templates"]) == {"T63"} and "27.50" not in result["text"]
    ctx["features"]["parts"] = []
    model.response.return_value = output(
        decision(facts=["warehouse_stock", "order_amount", "order_status", "shipping_cost"])
    )
    result = asyncio.run(assemble(model, cfg, ctx, lookup=lookup))
    assert result["kind"] == "human" and not result["text"]


isolated = pytest.mark.skipif(
    os.getenv("CRM_INTEGRATION_TEST") != "1", reason="isolated PostgreSQL only"
)


@isolated
def test_revisions_and_canonical_template_cards():
    with SessionLocal() as db:
        assert "S01" in active(db) and "S02" in active(db)
        assert (
            len(db.scalars(select(QuickReply).where(QuickReply.template_code.is_not(None))).all())
            >= 62
        )
        for code in ("T34", "T59", "T60", "T61", "T62", "T63"):
            row = db.scalar(select(QuickReply).where(QuickReply.template_code == code))
            version = CARDS[code]["version"]
            assert row.version == version
            edition = db.get(QuickReplyRevision, (row.id, version))
            assert edition.snapshot == {k: v for k, v in CARDS[code].items() if k != "version"}
        data = {"rules": SCRIPT["general"], "effective_date": "2026-12-04"}
        activate(db, "general", 1, None)
        assert active(db)["general"]["version"] == 1
        data = {**data, "effective_date": "2026-12-05"}
        ver = save(db, "general", data, None)
        assert active(db)["general"]["version"] == 1
        activate(db, "general", ver, None)
        activate(db, "general", 1, None)
        assert active(db)["general"]["version"] == 1
        assert (
            db.scalar(
                text("select count(*) from ai_script_events where code='general' and version=1")
            )
            >= 2
        )
        activate(db, "S02", 1, None, "disable")
        assert "S02" not in active(db)
        assert (
            db.scalar(
                text("select content from ai_script_revisions where code='S01' and version=1")
            )
            == SCRIPT["situations"]["S01"]
        )
        db.rollback()


@isolated
def test_concurrent_budget_reservation_and_warning():
    # A unique rate-independent spend baseline permits two threads to contend for the last operation.
    with SessionLocal() as db:
        spent = Decimal(db.scalar(select(func.coalesce(func.sum(AIUsage.cost_usd), 0))))
        who = uid()
        db.add(User(id=who, email=mailbox_id(), role="admin", password_hash=uid()))
        db.commit()
    body = {"model": "synthetic", "max_output_tokens": 1000, "input": "one"}
    cfg = AIConfig(monthly_limit=float(spent + Decimal(".0015")), rates={"synthetic": [0, 1]})
    sync = Barrier(2)

    def acquire(_):
        sync.wait()
        try:
            return reserve(body)
        except AIError as e:
            return str(e)

    with patch("app.services.ai_budget.settings", return_value=cfg):
        with ThreadPoolExecutor(2) as pool:
            holds = list(pool.map(acquire, range(2)))
        assert holds.count("monthly_budget") == 1
        hold = next(h for h in holds if not isinstance(h, str))
        settle(hold, None, "synthetic", "classification", {"output_tokens": 1000}, None)
        cfg.monthly_limit = float(spent + Decimal(".001"))
        with pytest.raises(AIError, match="monthly_budget"):
            reserve(body)
        cfg.monthly_limit = float(spent + Decimal(".002"))
        hold = reserve(body)
        settle(hold, None, "synthetic", "generation", {"output_tokens": 1000}, None)
    with SessionLocal.begin() as db:
        assert (
            db.scalar(
                select(func.count(Notification.id)).where(
                    Notification.user_id == who, Notification.kind == "ai.budget"
                )
            )
            == 1
        )
        assert db.scalar(text("SELECT count(*) FROM ai_budget_reservations")) == 0


@isolated
class TestSyntheticDialog:
    @pytest.mark.parametrize("channel", ["whatsapp", "email"])
    def test_manual_card_language_and_reading_failure(self, channel):
        from app.models import Customer
        from app.services import ai

        setup = bilingual.BilingualAcceptance("runTest")
        setup.setUp()
        try:
            with SessionLocal.begin() as db:
                row = db.get(AIDraft, setup.did)
                row.state = "queued"
                c = db.get(Conversation, setup.cid)
                c.chat_type, c.assignee_id = channel, setup.user
                if channel == "email":
                    row.policy = {"manual_requested": True}
                db.get(Customer, setup.customer).translation_client_language = "de"
                activate(db, "general", 1, None)

            async def translate(source, language, target):
                if target == "de":
                    return "Betrag 25 USD."
                raise AIError("provider_unavailable")

            async def template(_adapter, _cfg, context, **kwargs):
                assert context["client_language"] == "de" and context["manager_language"] == "ru"
                return {
                    "kind": "template",
                    "text": "Amount USD 25.",
                    "language": "en",
                    "reason": "",
                    "basis": {"templates": {"T33": 1}},
                    "client_language": "de",
                }

            with (
                patch("app.services.ai.get_setting", return_value=uid()),
                patch("app.services.sales_drafts.assemble", new=template),
                patch("app.services.translations.translate_text", new=translate),
            ):
                asyncio.run(ai.process_draft({}, setup.did))
            with SessionLocal() as db:
                draft = db.get(AIDraft, setup.did)
                assert (draft.state, draft.body, draft.language) == (
                    "ready",
                    "Amount USD 25.",
                    "en",
                )
                assert draft.manager_versions["de"] == "Betrag 25 USD."
                assert not draft.manager_versions.get("ru")
            reply = setup.client.post(
                "/api/drafts/" + setup.did + "/send-edited",
                json={
                    "final_text": "Betrag 35 USD.",
                    "source_language": "de",
                    "target_language": "client",
                },
            )
            assert reply.status_code == 409 and reply.json()["detail"]["code"] == "confirm_draft_values"
            with patch(
                "app.services.translations.translate_text",
                side_effect=AssertionError("unexpected translation"),
            ):
                direct = setup.client.post(
                    "/api/drafts/" + setup.did + "/send",
                    json={"source_language": "ru", "target_language": "en"},
                )
                assert direct.status_code in (200, 201)
                with SessionLocal() as db:
                    sender = db.get(User, setup.user).name
                    assert db.get(Message, direct.json()["id"]).delivery_body == (
                        f"Amount USD 25.\n\nBest regards, {sender} CRDI.ONLINE\n"
                    )
        finally:
            setup.tearDown()

    @pytest.mark.parametrize("client", ["de", "fr"])
    @pytest.mark.parametrize("reading", ["en", "ru"])
    @pytest.mark.parametrize(
        "choice", [None, "client", "en", "it"], ids=["default", "client", "english", "other"]
    )
    @pytest.mark.parametrize("channel", ["whatsapp", "email"])
    def test_exact_canonical_delivery(self, client, reading, choice, channel):
        from email import policy
        from email.parser import BytesParser

        from app.models import Customer
        from app.services import ai

        setup = bilingual.BilingualAcceptance("runTest")
        setup.setUp()
        sender = "É-" + uid()[:6]
        signoff = f"Best regards, {sender} CRDI.ONLINE\n"
        footer = "Sales team\nContact us by email." if reading == "en" else ""
        translations = {
            "de": "Erstattung 25 USD. Bitte fordern Sie 25 USD an.  ",
            "fr": "Remboursement de 25 USD. Demandez 25 USD.\n\n",
            "it": "Rimborso di 25 USD. Richieda 25 USD.",
            "ru": "Возврат 25 долларов. Запросите 25 долларов.",
        }
        calls = []

        async def translate(source, language, target):
            assert source == canonical and language == "en" and target != "en"
            assert target not in calls
            calls.append(target)
            return translations[target]

        try:
            with SessionLocal.begin() as db:
                row = db.get(AIDraft, setup.did)
                row.state = "queued"
                db.get(User, setup.user).manager_language = reading
                db.get(Conversation, setup.cid).assignee_id = setup.user
                db.get(Conversation, setup.cid).chat_type = channel
                if channel == "email":
                    row.policy = {"manual_requested": True}
                actor = db.get(User, setup.other)
                actor.display_name, actor.manager_language, actor.mail_signature = sender, reading, footer
                card = db.scalar(select(QuickReply).where(QuickReply.template_code == "T26"))
                customer = db.get(Customer, setup.customer)
                canonical = card.body.replace("[AMOUNT]", "25").replace("Hello!", f"Hello {customer.name}!")
                customer.name_manual = True
                customer.translation_client_language, customer.translate_outgoing = client, False
                activate(db, "general", 1, None)

            async def template(_adapter, _cfg, context, **kwargs):
                assert (
                    context["client_language"] == client and context["manager_language"] == reading
                )
                return dict(
                    kind="template",
                    text=canonical,
                    language="en",
                    reason="",
                    client_language=client,
                    basis={"templates": {"T26": 1}, "facts": [], "catalog_ttl_hours": 48},
                )

            with (
                patch("app.services.ai.get_setting", return_value="fixture"),
                patch("app.services.sales_drafts.assemble", new=template),
                patch("app.services.translations.translate_text", new=translate),
            ):
                asyncio.run(ai.process_draft({}, setup.did))
                panel = setup.client.get("/api/conversations/" + setup.cid + "/draft").json()[
                    "item"
                ]
                assert panel["language"] == "en" and panel["body"] == canonical
                assert panel["manager_text"] == translations.get(reading, canonical)
                before = list(calls)
                payload = {} if choice is None else {"target_language": choice}
                path = "/api/drafts/" + setup.did + "/send"
                if choice == "client":
                    path += "-edited"
                    payload["final_text"] = panel["manager_text"]
                reply = setup.other_client.post(path, json=payload)
                assert reply.status_code in (200, 201)
                assert setup.other_client.post(path, json=payload).json()["id"] == reply.json()["id"]
                target = client if choice == "client" else choice or reading
                with SessionLocal() as db:
                    msg = db.get(Message, reply.json()["id"])
                    assert msg.delivery_target_language == target and msg.author_id == setup.other
                    assert db.get(AIDraft, setup.did).body == canonical
                from app.integrations.mail_delivery import reply_message
                from app.services.outbox import deliver_message

                wire = []

                async def wa(payload):
                    wire.append(payload["text"])
                    return {"messageId": uid()}

                async def mail(_credential, _channel, _to, message_id, parent, text, _file):
                    letter = reply_message(
                        mailbox_id(), mailbox_id(), message_id, parent, text
                    )
                    received = BytesParser(policy=policy.default).parsebytes(letter.as_bytes())
                    wire.append(received.get_content())
                    return {"messageId": uid()}

                with (
                    patch("app.services.outbox.get_setting", return_value="fixture"),
                    patch("app.services.outbox.WazzupAdapter.send_message", side_effect=wa),
                    patch("app.services.mail_dialogs.deliver_mail", side_effect=mail),
                ):
                    asyncio.run(deliver_message({"redis": AsyncMock()}, reply.json()["id"]))
                assert len(wire) == 1
                delivered = wire[0]
                unsigned = translations.get(target, canonical)
                # Compare the entire body, including trailing spaces and newlines, before the signatures.
                assert delivered[:len(unsigned)] == unsigned
                padding = {"en": "\n", "fr": ""}.get(target, "\n\n")
                mail_footer = "\n\n" + footer if channel == "email" and footer else ""
                assert delivered[len(unsigned):] == padding + signoff + mail_footer
                assert delivered.count(signoff) == 1
                if target == "en":
                    quick = setup.other_client.post("/api/reply-templates/T26/render", json={
                        "version": 3, "conversation_id": setup.cid, "values": {"amount": "25"},
                    })
                    assert quick.status_code == 200
                    assert delivered == quick.json()["text"] + mail_footer
                assert calls == (before + ["it"] if choice == "it" else before)
                assert sorted(calls) == sorted({client, reading, target} - {"en"})
        finally:
            setup.tearDown()

    @pytest.mark.parametrize("key", ["", uid()], ids=["without_key", "with_key"])
    def test_unapproved_script_does_not_escalate_photo(self, key):
        from app.services import ai

        setup = bilingual.BilingualAcceptance("runTest")
        setup.setUp()
        try:
            with SessionLocal.begin() as db:
                activate(db, "general", 1, None, action="disable")
                row = db.get(AIDraft, setup.did)
                row.state, row.body = "queued", ""
                message = db.get(Message, row.inbound_id)
                message.kind, message.body = "image", ""
                row.source_hash = ai.source_hash(message)
                db.get(Conversation, setup.cid).assignee_id = setup.user
            with (
                patch("app.services.ai.get_setting", return_value=key),
                patch("app.services.ai.alert") as alert,
            ):
                asyncio.run(ai.process_draft({}, setup.did))
                alert.assert_not_called()
            with SessionLocal() as db:
                row = db.get(AIDraft, setup.did)
                assert (row.state, row.reason) == ("awaiting_script", "script_not_approved")
                assert not db.get(Conversation, setup.cid).needs_human
            panel = setup.client.get("/api/conversations/" + setup.cid + "/draft")
            assert panel.json()["script_approved"] is False
        finally:
            setup.tearDown()

    @pytest.mark.parametrize("case_id", [37, 55, 56])
    def test_worker_note_queue_and_source_visibility(self, case_id):
        # Create a completely synthetic conversation using the existing authenticated test transport.
        fixture_case = bilingual.BilingualAcceptance("runTest")
        fixture_case.setUp()
        try:
            from app.services import ai
            from app.services.ai import process_draft

            with SessionLocal.begin() as db:
                row = db.get(AIDraft, fixture_case.did)
                row.state, row.decision = "queued", "pending"
                message = db.get(Message, row.inbound_id)
                message.body = "Do you have 97133-L1100?"
                row.source_hash = ai.source_hash(message)
                activate(db, "general", 1, None)
            cfg, ctx, lookup, _ = fixture(CASES[case_id - 1])
            model = AsyncMock()
            model.response.return_value = output(decision(facts=["price"], templates=[]))

            async def using_fixture(a, c, x, checking):
                return await assemble(a, c, x, lookup=lookup, checking=checking)

            with (
                patch("app.services.ai.get_setting", return_value=uid()),
                patch("app.services.sales_drafts.collect", return_value=ctx),
                patch("app.integrations.openai.OpenAIAdapter.billed", return_value=model),
                patch("app.services.sales_drafts.assemble", new=using_fixture),
                patch(
                    "app.services.outbox.WazzupAdapter.send_message", new_callable=AsyncMock
                ) as transport,
            ):
                asyncio.run(process_draft({}, fixture_case.did))
                with SessionLocal() as db:
                    row = db.get(AIDraft, fixture_case.did)
                    c = db.get(Conversation, fixture_case.cid)
                    assert (
                        row.state == "ready"
                        and c.needs_human
                        and c.human_reason == "Нет у дилеров, запросить поставщиков: 97133L1100"
                    )
                    assert row.auto_at is None and not db.scalar(
                        select(Message.id).where(
                            Message.conversation_id == c.id, Message.direction == "out"
                        )
                    )
                    assert "tool_calls" not in describe(row)
                    stale = dict(row.policy)
                    basis = dict(stale["basis"])
                    basis["facts"] = [
                        {**f, "checked_at": (now() - timedelta(hours=49)).isoformat()}
                        for f in basis["facts"]
                    ]
                    row.policy = {**stale, "basis": basis}
                    assert describe(row)["catalog_stale"]
                    assert "found" in {f["kind"] for f in basis["facts"]}
                    db.commit()
                sent = fixture_case.client.post(
                    "/api/drafts/" + fixture_case.did + "/send",
                    json={"source_language": "en", "target_language": "original"},
                )
                assert sent.status_code in (200, 201)
                with SessionLocal() as db:
                    assert (
                        db.get(Conversation, fixture_case.cid).human_reason
                        == "Нет у дилеров, запросить поставщиков: 97133L1100"
                    )
                with patch("app.api.ai.get_setting", return_value=uid()):
                    refreshed = fixture_case.client.post(
                        "/api/conversations/" + fixture_case.cid + "/draft/regenerate"
                    )
                assert refreshed.status_code == 201
                new_id = refreshed.json()["id"]
                _, _, lookup, _ = fixture(CASES[57])
                asyncio.run(process_draft({}, new_id))
                with SessionLocal() as db:
                    snapshot = describe(db.get(AIDraft, new_id))
                    assert not snapshot["catalog_stale"]
                    assert any(f["value"] == "43.75" for f in snapshot["policy"]["basis"]["facts"])
                    assert snapshot["policy"]["basis"]["templates"] == {"T33": CARDS["T33"]["version"]}
                sent = fixture_case.client.post(
                    "/api/drafts/" + new_id + "/send",
                    json={"source_language": "en", "target_language": "original"},
                )
                assert sent.status_code == 200 or sent.status_code == 201
                with SessionLocal() as db:
                    assert (
                        db.get(Conversation, fixture_case.cid).human_reason
                        == "Нет у дилеров, запросить поставщиков: 97133L1100"
                    )
                transport.assert_not_called()
        finally:
            fixture_case.tearDown()
