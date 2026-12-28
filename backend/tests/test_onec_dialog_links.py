"""Only synthetic local conversations. All HTTP transports are intercepted."""

import asyncio
import os
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select, text, update
from sqlalchemy.orm import sessionmaker

from app.core.db import Base, engine
from app.models import Conversation, Customer, CustomerIdentity, CustomerOneCLink, Message, now, uid
from app.services import customer_orders
from app.services import onec_customers as cache
from app.services import onec_dialog_links as links
from app.services.onec_dialog_links import ConversationOneCLink as Link

EMAIL = "buyer@example.invalid"
PHONE = "+12025550123"
SETTINGS = ("https://service.invalid/prod", "user", "fake")


@pytest.fixture
def upstream(monkeypatch):
    item = dict(
        number="7788",
        number_1c="00НФ-005432",
        date="2026-03-26",
        amount=120,
        project="test",
        shipping_number="",
    )
    account = dict(name="Buyer", emails=[EMAIL], phones=[], realizations=["7788"], orders=[item])
    invoice = dict(
        id=uid(),
        client_code="TEST",
        number=item["number_1c"],
        client_emails=[EMAIL],
        client_phones=[],
        date=item["date"] + "T10:20:00",
    )
    remote = SimpleNamespace(
        invoice=invoice, accounts=[account], phones=[], calls=[], code=200, callback=None
    )

    def serve(request):
        assert request.method == "GET" and request.url.host == "service.invalid"
        remote.calls.append(request.url.path)
        if remote.callback:
            remote.callback()
        if request.url.path == "/prod/hs/koravto/orders":
            if remote.code != 200:
                return httpx.Response(remote.code, json={"error": "invoice_not_found"})
            return httpx.Response(200, json=invoice)
        assert request.url.path == "/prod/hs/koravto/customers"
        phone = request.url.params.get("phone")
        assert phone == PHONE[1:] if phone else request.url.params["email"] == EMAIL
        return httpx.Response(200, json={"clients": remote.phones if phone else remote.accounts})

    for name in ("Client", "AsyncClient"):
        factory = getattr(httpx, name)
        monkeypatch.setattr(
            httpx,
            name,
            lambda factory=factory, **kw: factory(transport=httpx.MockTransport(serve), **kw),
        )
    return remote


def check(upstream, kind="email"):
    link = Link(
        invoice_id=upstream.invoice["id"],
        number_1c="00НФ-005432",
        client_code="TEST",
        phone=PHONE,
        contact_type=kind,
        contact_value=EMAIL if kind == "email" else PHONE,
    )
    return asyncio.run(links._verify(SETTINGS, link))


def test_unique_email_no_invented_counterparty_id(upstream):
    result = check(upstream)
    assert result == upstream.accounts[0]
    assert "counterparty_id" not in result and "matched_email" not in result


def test_exact_phone_among_suffix_matches(upstream):
    upstream.accounts[0]["phones"] = ["+1 (202) 555-0123"]
    upstream.invoice["client_phones"] = [PHONE]
    upstream.phones = [dict(upstream.accounts[0], phones=["+12125550123"]), upstream.accounts[0]]
    assert check(upstream, "phone") == upstream.accounts[0]
    upstream.phones.append(upstream.accounts[0])
    with pytest.raises(links.Rejected, match="phone_conflict"):
        check(upstream, "phone")


@pytest.mark.parametrize(
    "reason",
    [
        "invoice_not_found",
        "invoice_owner_changed",
        "email_not_unique",
        "email_not_on_invoice",
        "phone_conflict",
        "invoice_not_in_account",
        "email_not_confirmed",
        "counterparty_changed",
    ],
)
def test_fail_closed(upstream, reason):
    if reason == "invoice_not_found":
        upstream.code = 404
    elif reason == "invoice_owner_changed":
        upstream.invoice["client_code"] = "other"
    elif reason == "email_not_unique":
        upstream.accounts *= 2
    elif reason == "email_not_on_invoice":
        upstream.invoice["client_emails"] = []
    elif reason == "phone_conflict":
        upstream.phones = [dict(name="Other", phones=[PHONE], realizations=[])]
    elif reason == "invoice_not_in_account":
        upstream.accounts[0]["orders"][0]["date"] = "2025-03-26"
    elif reason == "email_not_confirmed":
        upstream.accounts[0]["emails"] = []
    elif reason == "counterparty_changed":
        upstream.invoice["counterparty_id"] = uid()
    with pytest.raises(links.Rejected, match=reason):
        check(upstream)


@pytest.fixture
def case(monkeypatch, upstream):
    if os.getenv("CRM_INTEGRATION_TEST") != "1":
        pytest.skip("Requires isolated PostgreSQL")
    with engine.connect() as conn:
        with conn.begin() as outer:
            schema = "test_" + uuid4().hex
            conn.execute(text(f"CREATE SCHEMA {schema}"))
            conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            tables = {Message.__table__, CustomerOneCLink.__table__}
            while True:
                deps = {fk.column.table for table in tables for fk in table.foreign_keys}
                if not deps - tables:
                    break
                tables |= deps
            Base.metadata.create_all(conn, tables=list(tables))
            Link.__table__.create(conn, checkfirst=True)
            Link.__table__.create(conn, checkfirst=True)
            session = sessionmaker(
                bind=conn, expire_on_commit=False, join_transaction_mode="create_savepoint"
            )
            for mod in (cache, links):
                monkeypatch.setattr(mod, "SessionLocal", session)
            for mod in (cache, customer_orders):
                monkeypatch.setattr(mod, "connection_settings", lambda db: (SETTINGS, "test"))
            with session.begin() as db:
                owner, other = uid(), uid()
                db.add_all([Customer(id=owner), Customer(id=other)])
                db.flush()
                ident = CustomerIdentity(
                    customer_id=owner, type="phone", verified=True, value=PHONE
                )
                db.add(ident)
                db.flush()
                c = Conversation(
                    id=uid(),
                    customer_id=owner,
                    customer_identity_id=ident.id,
                    channel_id=uid(),
                    chat_id=PHONE[1:],
                    phone=PHONE,
                )
                db.add(c)
                db.flush()
                message = Message(
                    conversation_id=c.id,
                    channel_id=c.channel_id,
                    external_id=uid(),
                    direction="in",
                    author_type="customer",
                    body="My address is " + EMAIL + ".",
                )
                db.add(message)
            args = dict(
                conversation_id=c.id,
                invoice_id=upstream.invoice["id"],
                number_1c="00НФ-005432",
                client_code="TEST",
                contact_type="email",
                contact_value=EMAIL,
                expected_customer_id=owner,
                expected_chat_id=c.chat_id,
                expected_phone=c.phone,
            )
            yield SimpleNamespace(
                session=session,
                args=args,
                cid=c.id,
                owner=owner,
                other=other,
                message=message.id,
                remote=upstream,
            )
            outer.rollback()


def refresh(case):
    with case.session.begin() as db:
        db.get(Conversation, case.cid).onec_attempted_at = now() - timedelta(hours=1)
    return asyncio.run(cache._refresh_customer(case.cid, force=True))


def test_dry_run_persist_refresh_and_idempotence(case):
    assert links.activate_dialog_link(**case.args) == "ready"
    with case.session() as db:
        assert db.get(Link, case.cid) is None
        assert db.get(Conversation, case.cid).onec_clients == []
    assert links.activate_dialog_link(**case.args, dry_run=False) == "linked"
    assert links.activate_dialog_link(**case.args, dry_run=False) == "already_linked"
    assert refresh(case)["status"] == "matched"
    with case.session() as db:
        assert db.get(Customer, case.owner).order_count == 1
        assert db.get(Link, case.cid).active
        assert db.get(Conversation, case.cid).onec_clients == case.remote.accounts
        assert not db.scalar(select(CustomerIdentity.id).where(CustomerIdentity.type == "email"))


@pytest.mark.parametrize("verified,expected", [(True, "email_owner_conflict"), (False, "linked")])
def test_foreign_email_is_never_modified(case, verified, expected):
    with case.session.begin() as db:
        db.add(
            CustomerIdentity(type="email", value=EMAIL, customer_id=case.other, verified=verified)
        )
    assert links.activate_dialog_link(**case.args, dry_run=False) == expected
    with case.session() as db:
        existing = db.scalar(select(CustomerIdentity).where(CustomerIdentity.type == "email"))
        assert existing.customer_id == case.other and existing.verified is verified


def test_transient_error_keeps_stale_conflict_stays_hidden(case):
    assert links.activate_dialog_link(**case.args, dry_run=False) == "linked"
    case.remote.code = 503
    status = refresh(case)
    assert status["stale"] and status["clients"] and status["status"] == "unavailable"
    case.remote.code = 200
    assert refresh(case)["status"] == "matched"
    case.remote.invoice["client_code"] = "other"
    assert refresh(case)["status"] == "not_found"
    case.remote.invoice["client_code"] = "TEST"
    assert refresh(case)["clients"] == []
    with case.session() as db:
        link = db.get(Link, case.cid)
        assert not link.active and link.reason == "invoice_owner_changed"
        assert db.get(Customer, case.owner).order_count is None


def test_trigger_only_invalidates_linked_conversation(case):
    assert links.activate_dialog_link(**case.args, dry_run=False) == "linked"
    with case.session.begin() as db:
        other = Conversation(
            id=uid(),
            channel_id=uid(),
            chat_id=uid(),
            customer_id=case.owner,
            onec_clients=[{"name": "unaffected"}],
        )
        db.add(other)
        db.flush()
        db.execute(update(Conversation).values(customer_id=case.other))
    with case.session() as db:
        assert db.get(Conversation, case.cid).onec_clients == []
        assert not db.get(Link, case.cid).active
        assert db.get(Conversation, other.id).onec_clients == [{"name": "unaffected"}]


@pytest.mark.parametrize(
    "fields",
    [
        {"body": "other" + EMAIL},
        {"direction": "out"},
        {"deleted": True},
        {"is_private_note": True},
    ],
)
def test_inbound_evidence_only(case, fields):
    with case.session.begin() as db:
        db.execute(update(Message).where(Message.id == case.message).values(**fields))
    assert links.activate_dialog_link(**case.args, dry_run=False) == "missing_inbound_email"
    assert not case.remote.calls


def test_unlinked_chats_use_the_original_lookup(case):
    assert refresh(case)["status"] == "not_found"
    assert case.remote.calls == ["/prod/hs/koravto/customers"]


def test_phone_identity_only_and_no_suffix_fallback(case):
    case.args.update(contact_type="phone", contact_value=PHONE)
    case.remote.accounts[0]["phones"] = [PHONE]
    case.remote.invoice["client_phones"] = [PHONE]
    suffix = dict(name="Other", realizations=[], phones=["+12125550123"])
    case.remote.phones = [suffix, case.remote.accounts[0]]
    assert links.activate_dialog_link(**case.args, dry_run=False) == "linked"
    assert refresh(case)["clients"] == case.remote.accounts
    case.remote.phones = [suffix]
    assert refresh(case)["clients"] == []
    assert refresh(case)["status"] == "not_found"


def test_invalid_owner_and_identity_rejected_before_io(case):
    params = dict(case.args, expected_customer_id=case.other)
    assert links.activate_dialog_link(**params, dry_run=False) == "owner_changed"
    with case.session.begin() as db:
        db.execute(
            update(CustomerIdentity)
            .where(CustomerIdentity.customer_id == case.owner)
            .values(verified=False)
        )
    assert links.activate_dialog_link(**case.args, dry_run=False) == "unverified_phone"
    assert not case.remote.calls


def test_configuration_change_disables_link_without_busy_loop(case, monkeypatch):
    assert links.activate_dialog_link(**case.args, dry_run=False) == "linked"
    for module in (cache, customer_orders):
        monkeypatch.setattr(module, "connection_settings", lambda db: (SETTINGS, "other"))
    assert refresh(case)["status"] == "not_found"
    with case.session() as db:
        chat = db.get(Conversation, case.cid)
        assert chat.onec_config == "other" and chat.onec_next_at > now()
        assert not db.get(Link, case.cid).active


@pytest.fixture
def reviewed(case, monkeypatch):
    """A marked anchor, a live order and a partial code match from a different buyer."""
    from copy import deepcopy

    from app.api import onec_orders

    with case.session.begin() as db:
        chat = db.get(Conversation, case.cid)
        params = {k: v for k, v in case.args.items() if k not in ("contact_type", "contact_value")}
        params.update(
            expected_identity_id=chat.customer_identity_id,
            expected_channel_id=chat.channel_id,
            expected_config="test",
            expected_buyer="Buyer",
            invoice_date="2026-03-26",
        )
        db.get(Message, case.message).body = "What happened to order #7788?"

    anchor = dict(
        case.remote.invoice,
        client="Buyer",
        channel="#7788",
        project="test",
        country="US",
        country_name="United States",
        status="Заказ принят",
        amount=120,
        currency="840",
        deletion_mark=True,
    )
    live = dict(anchor, id=uid(), number="TEST-0002", channel="#7789", deletion_mark=False)
    other = dict(
        live,
        id=uid(),
        number="TEST-0003",
        channel="#7790",
        client_code="TEST-2",
        client="Unrelated",
        client_emails=["other@example.invalid"],
    )
    page = dict(
        page=1,
        page_size=100,
        total=3,
        orders=[other, anchor, live],
        filters=dict(projects=["test"], countries=["US"], statuses=["Заказ принят"]),
        include_deleted=True,
    )
    calls = []

    def fetch(values, query):
        if query == {"id": case.remote.invoice["id"]}:
            return deepcopy(case.remote.invoice)
        assert values == SETTINGS
        assert query == dict(q="TEST", include_deleted=1, contacts=1, page=1, page_size=100)
        calls.append(query.copy())
        return deepcopy(page)

    monkeypatch.setattr(onec_orders, "fetch_connected", fetch)
    return SimpleNamespace(params=params, anchor=anchor, live=live, page=page, calls=calls)


def assert_no_review_link(case):
    with case.session() as db:
        assert db.get(Link, case.cid) is None
        assert db.get(Conversation, case.cid).onec_clients == []
        assert not db.scalar(select(CustomerIdentity.id).where(CustomerIdentity.type == "email"))


def test_reviewed_link_filters_deleted_and_partial_code_matches(case, reviewed):
    activate = links.activate_reviewed_dialog_link
    assert activate(**reviewed.params, dry_run=True) == "ready"
    assert_no_review_link(case)
    assert activate(**reviewed.params, dry_run=False) == "linked"
    assert activate(**reviewed.params, dry_run=False) == "already_linked"
    reviewed.calls.clear()
    case.remote.calls.clear()
    status = refresh(case)
    assert reviewed.calls and case.remote.calls == ["/prod/hs/koravto/customers"]
    assert status["status"] == "matched"
    (account,) = status["clients"]
    assert account["name"] == "Buyer"
    assert [row["number_1c"] for row in account["orders"]] == [reviewed.live["number"]]
    assert account["realizations"] == [reviewed.live["channel"]]
    assert "other@example.invalid" not in str(account)
    with case.session() as db:
        link = db.get(Link, case.cid)
        assert link.active and link.invoice_id == reviewed.anchor["id"]
        assert db.get(Customer, case.owner).order_count == 1
        assert not db.scalar(select(CustomerIdentity.id).where(CustomerIdentity.type == "email"))

    reviewed.live["deletion_mark"] = True
    status = refresh(case)
    assert status["status"] == "matched"
    assert status["clients"][0]["orders"] == status["clients"][0]["realizations"] == []
    with case.session() as db:
        assert db.get(Customer, case.owner).order_count == 0


@pytest.mark.parametrize("removed", [True, False])
def test_reviewed_anchor_must_remain_with_same_buyer(case, reviewed, removed):
    assert links.activate_reviewed_dialog_link(**reviewed.params, dry_run=False) == "linked"
    if removed:
        reviewed.page["orders"].remove(reviewed.anchor)
        reviewed.page["total"] -= 1
    else:
        reviewed.anchor["client_code"] = "TEST-2"
    assert refresh(case)["clients"] == []
    with case.session() as db:
        assert not db.get(Link, case.cid).active
        assert db.get(Customer, case.owner).order_count is None


def test_reviewed_conflicting_phone_does_not_override_another_buyer(case, reviewed):
    case.remote.phones = [dict(name="Other", phones=[PHONE], realizations=[], orders=[])]
    assert links.activate_reviewed_dialog_link(**reviewed.params, dry_run=False) == "phone_conflict"
    assert_no_review_link(case)


@pytest.mark.parametrize(
    "change",
    [
        {"number": "TEST-REISSUED"},
        {"client_code": "TEST-2"},
        {"client": "Different Buyer"},
        {"date": "2026-03-27T00:00:00"},
    ],
)
def test_reviewed_rejects_replaced_invoice_before_writing(case, reviewed, change):
    reviewed.anchor.update(change)
    result = links.activate_reviewed_dialog_link(**reviewed.params, dry_run=False)
    assert result == "invoice_owner_changed"
    assert_no_review_link(case)


@pytest.mark.parametrize(
    "key,value",
    [
        ("include_deleted", None),
        ("include_deleted", 1),
        ("include_deleted", False),
        ("deletion_mark", None),
        ("deletion_mark", 0),
        ("deletion_mark", "false"),
    ],
)
def test_reviewed_requires_explicit_deletion_flags(case, reviewed, key, value):
    target = reviewed.page if key == "include_deleted" else reviewed.anchor
    if value is None:
        del target[key]
    else:
        target[key] = value
    result = links.activate_reviewed_dialog_link(**reviewed.params, dry_run=False)
    assert result == "invalid_response"
    assert_no_review_link(case)


@pytest.mark.parametrize(
    "field", ["expected_channel_id", "expected_identity_id", "expected_config"]
)
def test_reviewed_rejects_stale_preview(case, reviewed, field):
    reviewed.params[field] = uid()
    result = links.activate_reviewed_dialog_link(**reviewed.params, dry_run=False)
    assert result not in ("ready", "linked", "already_linked")
    assert_no_review_link(case)


def test_automatic_link_never_falls_back_to_reviewed_mode(case, reviewed):
    assert links.activate_dialog_link(**case.args, dry_run=False) == "missing_inbound_email"
    assert not reviewed.calls
    assert_no_review_link(case)
    assert refresh(case)["status"] == "not_found"
    assert not reviewed.calls


def test_reviewed_exact_chat_id_without_guessed_phone(case, reviewed, monkeypatch):
    from app.services.customers import chat_identity

    chat_id = "123456789012345"
    with case.session.begin() as db:
        chat = db.get(Conversation, case.cid)
        chat.chat_id = chat.phone = chat_id
        ident = db.get(CustomerIdentity, chat.customer_identity_id)
        ident.type = "wazzup_chat"
        ident.value = chat_identity(chat)
        ident.verified = False
    reviewed.params.update(expected_chat_id=chat_id, expected_phone=chat_id)

    async def lookup(self, value):
        assert value == chat_id
        return []

    monkeypatch.setattr(links.OneCAdapter, "customers_by_whatsapp_id", lookup)
    assert links.activate_reviewed_dialog_link(**reviewed.params, dry_run=False) == "linked"
    assert refresh(case)["status"] == "matched"
    with case.session.begin() as db:
        db.get(CustomerIdentity, reviewed.params["expected_identity_id"]).value = "different"
    assert refresh(case)["clients"] == []


@pytest.mark.parametrize(
    "field,updated", [("date", "2026-03-27T00:00:00"), ("client", "Other"), ("number", "NEW")]
)
def test_reviewed_changed_anchor_rejects_stale_approval(case, reviewed, field, updated):
    reviewed.anchor[field] = updated
    assert (
        links.activate_reviewed_dialog_link(**reviewed.params, dry_run=False)
        == "invoice_owner_changed"
    )
    assert_no_review_link(case)


def test_reviewed_prevents_unrelated_buyer_in_history(case, reviewed):
    reviewed.live["client"] = "Another customer"
    assert links.activate_reviewed_dialog_link(**reviewed.params, dry_run=False) == "buyer_conflict"
    assert_no_review_link(case)


def test_explicit_review_does_not_replace_an_existing_link(case, reviewed):
    with case.session.begin() as db:
        db.get(Message, case.message).body = "Contact " + EMAIL
    assert links.activate_dialog_link(**case.args, dry_run=False) == "linked"
    assert (
        links.activate_reviewed_dialog_link(**reviewed.params, dry_run=False)
        == "existing_link_conflict"
    )
    with case.session() as db:
        assert db.get(Link, case.cid).contact_type == "email"
