"""Decision 29 through the send endpoints, using only synthetic conversations."""
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import AIDraft, Message, User, uid
from app.services.draft_assembly import template_reply
from app.services.supplier_facts import CatalogAnswer, CatalogKind
from tests import test_bilingual_dialogs as bilingual
from tests.sales_acceptance import CARDS
from tests.test_sales_script_v32 import isolated

pytestmark = isolated
PARTS = [
    CatalogAnswer("SX10000001", CatalogKind.AVAILABLE, "27.50", "FILTER"),
    CatalogAnswer("SX10000002", CatalogKind.LIKELY_UNAVAILABLE, "300.00", "PUMP"),
]


@pytest.fixture
def dialog():
    setup = bilingual.BilingualAcceptance("runTest")
    setup.setUp()
    yield setup
    setup.tearDown()


def prepare(dialog, code="T33", kind="template", reference=None):
    reference = reference or template_reply(CARDS[code], PARTS, {}, "")
    with SessionLocal.begin() as db:
        row = db.get(AIDraft, dialog.did)
        row.language, row.body, row.manager_versions = "en", reference, {}
        row.policy = {"kind": kind, "basis": {
            "templates": {code: 1}, "facts": [], "catalog_ttl_hours": 48}}
        if kind == "options":
            row.body = ""
            # The edited text may match the other option exactly.
            row.policy = {**row.policy, "options": [
                {"code": "T42", "text": reference.replace("27.50", "31.00")},
                {"code": code, "text": reference},
            ]}
    return reference


def send(dialog, text, **fields):
    return dialog.client.post(f"/api/drafts/{dialog.did}/send-edited", json={
        "final_text": text, "source_language": "en", "target_language": "en", **fields})


def question(dialog, reply, removed, added):
    assert reply.status_code == 409, reply.text
    data = reply.json()["detail"]
    assert data["code"] == "confirm_draft_values"
    assert sorted(data["removed"]) == sorted(removed)
    assert sorted(data["added"]) == sorted(added)
    with SessionLocal() as db:
        assert db.get(AIDraft, dialog.did).decision == "pending"
        assert not db.scalar(select(Message.id).where(
            Message.conversation_id == dialog.cid, Message.direction == "out"))
    return data["confirmation"]


@pytest.mark.parametrize("kind,old,new,removed,added", [
    ("template", "27.50", "31.00", "USD 27.50", "USD 31.00"),
    ("template", "SX10000001", "SX10000003", "SX10000001", "SX10000003"),
    ("options", "27.50", "31.00", "USD 27.50", "USD 31.00"),
    ("generate", "27.50", "31.00", "USD 27.50", "USD 31.00"),
])
def test_confirmation_sends_and_records_manager_edit(dialog, kind, old, new, removed, added):
    text = prepare(dialog, kind=kind).replace(old, new)
    fields = {"option_code": "T33"} if kind == "options" else {}
    removed_values, added_values = [removed], [added]
    if old == "SX10000001":
        removed_values.append("https://crdi.online/search?q=" + old)
        added_values.append("https://crdi.online/search?q=" + new)
    token = question(dialog, send(dialog, text, **fields), removed_values, added_values)
    sent = send(dialog, text, value_confirmation=token, **fields)
    assert sent.status_code == 200, sent.text
    assert send(dialog, text, **fields).json()["id"] == sent.json()["id"]
    with SessionLocal() as db:
        msg = db.get(Message, sent.json()["id"])
        row = db.get(AIDraft, dialog.did)
        assert row.decision == "edited"
        assert row.final_manager_text == msg.body and row.final_text == msg.delivery_body
        assert text.rstrip() in row.final_text and old not in msg.delivery_body


@pytest.mark.parametrize("edit", ["append", "words", "reorder"])
def test_values_retained(dialog, edit):
    original = prepare(dialog, "T61" if edit == "reorder" else "T33")
    if edit == "reorder":
        lines = original.splitlines(True)
        a, b = [i for i, line in enumerate(lines) if line.startswith("•")]
        lines[a], lines[b] = lines[b], lines[a]
        text = "".join(lines)
    elif edit == "append":
        text = original + "Shipping to Chile: USD 45"
    else:
        text = original.replace("Thank you", "Thanks")
    reply = send(dialog, text)
    assert reply.status_code == 200, reply.text


@pytest.mark.parametrize("edit,disabled", [("row", False), ("price", False), ("row", True), ("single", True)])
def test_removed_values_and_setting(dialog, edit, disabled):
    original = prepare(dialog, "T33" if edit == "single" else "T61")
    if edit == "row":
        text = "".join(line for line in original.splitlines(True) if "SX10000002" not in line)
        removed = ["SX10000002", "USD 300.00"]
    else:
        text = original.replace("USD 27.50", "USD 31.00" if edit == "single" else "")
        removed = ["USD 27.50"]
    if disabled:
        with SessionLocal.begin() as db:
            db.get(User, dialog.user).role = "admin"
        path = "/api/ai/settings"
        old = dialog.client.get(path).json()
        config = {**old["config"], "confirm_draft_value_changes": False}
        updated = dialog.client.put(path, json={"config": config, "version": old["version"]})
        assert updated.status_code == 200 and not updated.json()["config"]["confirm_draft_value_changes"]
    try:
        reply = send(dialog, text)
        if not disabled:
            token = question(dialog, reply, removed, [])
            reply = send(dialog, text, value_confirmation=token)
        assert reply.status_code == 200, reply.text
    finally:
        if disabled:
            restored = dialog.client.put(path, json={"config": old["config"], "version": updated.json()["version"]})
            assert restored.status_code == 200



def test_repeated_values_and_new_edit_after_question(dialog):
    source = prepare(dialog, reference="USD 8 and USD 8")
    text = source.replace(" and USD 8", "")
    token = question(dialog, send(dialog, text), ["USD 8"], [])
    edited = text + " including shipping"
    fresh = question(dialog, send(dialog, edited, value_confirmation=token), ["USD 8"], [])
    assert fresh != token
    assert send(dialog, edited, value_confirmation=fresh).status_code == 200


def test_translation_uses_confirmed_price(dialog):
    original = prepare(dialog)
    edited = original.replace("27.50", "31.00")
    fields = {"target_language": "client"}
    token = question(dialog, send(dialog, edited, **fields), ["USD 27.50"], ["USD 31.00"])
    fields["value_confirmation"] = token
    for target, expected in [(original, 422), (edited.replace("Price:", "السعر:"), 200)]:
        translator = AsyncMock(return_value=target)
        with patch("app.services.translations.translate_text", translator):
            reply = send(dialog, edited, **fields)
        assert reply.status_code == expected, reply.text
        translator.assert_awaited_once_with(edited, "en", "ar")
        if expected == 422:
            assert reply.json()["detail"]["code"] == "translation_values"
        else:
            assert "31.00" in reply.json()["delivery_text"]


def test_unfilled_marker_blocks_send(dialog):
    response = send(dialog, prepare(dialog) + " [PART NUMBER]")
    assert response.status_code == 422 and "метки" in response.json()["detail"]


def test_opened_reading_language(dialog):
    prepare(dialog, reference="Earlier USD 10")
    with SessionLocal.begin() as db:
        db.get(AIDraft, dialog.did).manager_versions = {"fr": "Devis 15 USD"}
    text = "Devis 17 USD"
    question(dialog, send(dialog, text, opened_language="fr"), ["USD 15"], ["USD 17"])


@pytest.mark.parametrize("edit", [True, False])
def test_inserted_quick_reply_ignores_surrounding_values(dialog, edit):
    response = dialog.client.post("/api/reply-templates/T02/render", json={
        "version": 3, "conversation_id": dialog.cid,
        "values": {"part_no": "ABC123", "order_no": "731", "days": "3", "ship_day":"tomorrow"}})
    assert response.status_code == 200, response.text
    rendered = response.json()
    original = rendered["text"]
    inserted = original.replace("ABC123", "ABC456") if edit else original
    prefix = "My reference ABC123, USD 80.\n"
    body = {"client_id": uid(), "text": prefix + inserted + "\nShipping USD 45.",
            "source_language": "en", "target_language": "original", "inserted_templates": [{
                "proof": rendered["template_proof"], "start": len(prefix), "end": len(prefix + inserted)}]}
    path = f"/api/conversations/{dialog.cid}/messages"
    reply = dialog.client.post(path, json=body)
    if edit:
        token = question(dialog, reply, ["ABC123"], ["ABC456"])
        reply = dialog.client.post(path, json={**body, "value_confirmation": token})
    assert reply.status_code == 201 and reply.json()["text"] == body["text"]


def test_manager_can_edit_an_older_template_without_an_english_reading(dialog):
    source = prepare(dialog, reference="Montant 25 USD.")
    with SessionLocal.begin() as db:
        db.get(AIDraft, dialog.did).language = "fr"
    edited = source.replace("25", "31")
    fields = {"source_language": "fr", "target_language": "fr"}
    token = question(dialog, send(dialog, edited, **fields), ["USD 25"], ["USD 31"])
    assert send(dialog, edited, value_confirmation=token, **fields).status_code == 200


@pytest.mark.parametrize("mode", ["direct", "unchanged", "edited"])
def test_458_459_combined_draft_send_and_confirmation(dialog, mode):
    from tests.test_reply_composition import NUMBER, draft

    reply = draft(f"Price for {NUMBER}? Delivery time? Weight?", ["T41", "T15"], price=True)
    body = reply["text"]
    with SessionLocal.begin() as db:
        row = db.get(AIDraft, dialog.did)
        row.language, row.body, row.manager_versions = "en", body, {}
        row.policy = {"kind": "template", "basis": reply["basis"]}
    if mode == "direct":
        response = dialog.client.post(f"/api/drafts/{dialog.did}/send", json={
            "source_language": "en", "target_language": "en"})
    elif mode == "unchanged":
        response = send(dialog, body)
    else:
        body = body.replace("27.50", "31.00")
        token = question(dialog, send(dialog, body), ["USD 27.50"], ["USD 31.00"])
        response = send(dialog, body, value_confirmation=token)
    assert response.status_code == 200, response.text
    with SessionLocal() as db:
        row = db.get(AIDraft, dialog.did)
        assert row.decision == ("edited" if mode == "edited" else "sent")
        assert row.policy["basis"]["combined_codes"] == ["T33", "T41", "T15"]
        assert row.policy["basis"]["templates"] == reply["basis"]["templates"]
        assert body.rstrip() in row.final_text and row.final_text.count("Best regards,") == 1
