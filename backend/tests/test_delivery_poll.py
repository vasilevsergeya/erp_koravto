"""Integration of scheduling and display. No live carrier or 1C access."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import shipment_statuses
from app.api.auth import current_user
from app.core.db import get_db
from app.fedex.model import FedexDocument
from app.models import EmsDocument
from app.services import delivery_poll as poll
from app.services.delivery import DeliveryLookup, ShipmentStatus, attach_customers
from app.services.delivery_types import DeliveryEvent

START = datetime(2026, 1, 1, tzinfo=UTC)
EMS = "EG000000123KR"
FEDEX = "123456789012"
INVOICE = str(uuid4())


@compiles(JSONB, "sqlite")
def json_as_text(type_, compiler, **kw):
    return "JSON"


@pytest.fixture
def sessions(monkeypatch):
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    for model in (EmsDocument, FedexDocument, ShipmentStatus):
        model.__table__.create(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(poll, "SessionLocal", session)
    monkeypatch.setattr(poll, "now", lambda: START)
    return session


def ems(track=EMS, mode="production", state="ready", **receipt):
    return EmsDocument(
        invoice_id=INVOICE,
        mode=mode,
        state=state,
        created_at=START,
        fingerprint=str(uuid4()),
        snapshot="unused",
        receipt={"tracking": track, "prcpaymethcd": "12", **receipt},
    )


def fedex(track=FEDEX, state="ready"):
    return FedexDocument(
        invoice_id=INVOICE,
        state=state,
        tracking=track,
        created_at=START,
        service="INTERNATIONAL_ECONOMY",
        duties="DDU",
        invoice="ETD",
        snapshot="unused",
        onec_sync="pending",
    )


def test_only_issued_numbers_and_reissues(sessions, monkeypatch):
    old = "UP000000222KR"
    with sessions.begin() as db:
        db.add_all(
            [
                ems(state="saving"),
                ems(old, replaced_by="next"),
                ems(mode="dev"),
                ems(mode="preview"),
                ems(state="rejected"),
                ems(state="uncertain"),
                ems(prcpaymethcd="10"),
                ems("MG000000001KR"),
                ems("not-a-number"),
                fedex(),
                fedex("111111111111", "cancelled"),
                fedex("bad"),
                fedex("222222222222", "uncertain"),
                fedex("333333333333", "rejected"),
            ]
        )
    post = Mock(side_effect=lambda n: None if n == old else DeliveryEvent("in_transit"))
    express = Mock(return_value={FEDEX: DeliveryEvent("delivered")})
    monkeypatch.setattr(poll, "fetch_ems", post)
    monkeypatch.setattr(poll, "fetch_fedex", express)
    for carrier in ("ems", "fedex", "ems", "fedex"):
        poll.poll(carrier)
    assert sorted(call.args[0] for call in post.call_args_list) == [EMS, old]
    assert express.call_count == 1
    assert sorted(express.call_args.args[0]) == ["111111111111", FEDEX]
    with sessions() as db:
        rows = {r.tracking: r for r in db.scalars(select(ShipmentStatus))}
        assert len(rows) == 4
        assert rows[FEDEX].next_check is None
        assert rows["111111111111"].failures == 1
        assert rows[old].status == "created"
        assert rows[old].next_check == (START + timedelta(days=1)).replace(tzinfo=None)
        assert rows[EMS].status == "in_transit"
        assert rows[EMS].next_check == (START + poll.INTERVAL).replace(tzinfo=None)
        assert db.get(FedexDocument, rows[FEDEX].document_id).onec_sync == "pending"


@pytest.mark.parametrize(
    ("carrier", "make_doc", "initial"),
    [
        ("ems", ems, None),
        ("ems", lambda: ems("UP000000222KR"), DeliveryEvent("created")),
        ("fedex", fedex, DeliveryEvent("created")),
        ("fedex", fedex, None),
    ],
)
def test_poll_interval_follows_delivery_status(sessions, carrier, make_doc, initial):
    with sessions.begin() as db:
        db.add(make_doc())
    with sessions() as db:
        at = START
        for event, delay in (
            (initial, timedelta(minutes=15)),
            (DeliveryEvent("created"), timedelta(minutes=15)),
            (DeliveryEvent("accepted"), timedelta(hours=2)),
            (DeliveryEvent("in_transit"), timedelta(hours=2)),
        ):
            (check,) = poll.claim(db, carrier, at)
            poll.record(db, check, event, at)
            db.commit()
            at += delay
            assert not poll.claim(db, carrier, at - timedelta(seconds=1))
        (check,) = poll.claim(db, carrier, at)
        poll.record(db, check, DeliveryEvent("delivered"), at)
        db.commit()
        assert not poll.claim(db, carrier, at + timedelta(days=30))


def test_created_retries_back_off_until_success(sessions):
    with sessions.begin() as db:
        db.add(fedex())
    with sessions() as db:
        (check,) = poll.claim(db, "fedex", START)
        poll.record(db, check, None, START)
        db.commit()
        at = START + timedelta(minutes=15)
        for minutes in (15, 30, 60, 120, 120):
            (check,) = poll.claim(db, "fedex", at)
            poll.record(db, check, None, at, failed=True)
            db.commit()
            at += timedelta(minutes=minutes)
            assert not poll.claim(db, "fedex", at - timedelta(seconds=1))
        (check,) = poll.claim(db, "fedex", at)
        poll.record(db, check, DeliveryEvent("created"), at)
        db.commit()
        assert poll.claim(db, "fedex", at + timedelta(minutes=15))


def test_recovery_stale_lease_and_terminal(sessions):
    with sessions.begin() as db:
        db.add(ems())
    with sessions() as db:
        (first,) = poll.claim(db, "ems", START)
        assert not poll.claim(db, "ems", START)
        (second,) = poll.claim(db, "ems", first.lease)
        poll.record(db, first, DeliveryEvent("delivered"), second.lease)
        poll.record(db, second, DeliveryEvent("accepted", START), first.lease)
        db.commit()
        (third,) = poll.claim(db, "ems", first.lease + poll.INTERVAL)
        poll.record(db, third, None, third.lease, failed=True)
        db.commit()
        state = DeliveryLookup(db, [EMS]).get(INVOICE, EMS)
        assert state["unavailable"] and state["status"] == "accepted"
        assert state["checked_at"] == first.lease.replace(tzinfo=None)
        (fourth,) = poll.claim(db, "ems", third.lease + timedelta(minutes=15))
        poll.record(
            db, fourth, DeliveryEvent("delivered", START - timedelta(days=10)), fourth.lease
        )
        db.commit()
        assert DeliveryLookup(db, [EMS]).get(INVOICE, EMS)["status"] == "accepted"
        (fifth,) = poll.claim(db, "ems", fourth.lease + timedelta(minutes=30))
        poll.record(db, fifth, DeliveryEvent("delivered", fifth.lease), fifth.lease)
        db.commit()
        assert not poll.claim(db, "ems", START + timedelta(days=10))
        assert not DeliveryLookup(db, [EMS]).get(INVOICE, EMS)["unavailable"]


def test_customer_copy_and_authenticated_cache_refresh(sessions):
    doc_id = str(uuid4())
    data = {
        "orders": [
            {"shipping_number": EMS},
            {"shipping_number": FEDEX},
            {"shipping_number": EMS, "order_id": str(uuid4())},
        ]
    }
    snapshot = {"clients": [data], "candidates": [data]}
    with sessions.begin() as db:
        db.add(
            ShipmentStatus(document_id=doc_id, invoice_id=INVOICE, tracking=EMS, status="customs")
        )
    with sessions() as db:
        attach_customers(db, [snapshot])
    for key in ("clients", "candidates"):
        orders = snapshot[key][0]["orders"]
        assert orders[0]["delivery"]["label"] == "На таможне"
        assert orders[0]["delivery"]["document_id"] == doc_id
        assert "delivery" not in orders[1] and "delivery" not in orders[2]
    assert "delivery" not in data["orders"][0]
    app = FastAPI()
    app.include_router(shipment_statuses.router)
    url = "/api/shipment-statuses"
    with sessions() as db, TestClient(app) as client:
        app.dependency_overrides[get_db] = lambda: db
        assert client.post(url, json={"ids": [doc_id]}).status_code == 401
        app.dependency_overrides[current_user] = lambda: SimpleNamespace(role="manager")
        result = client.post(url, json={"ids": [doc_id, str(uuid4())]}).json()
        assert result == {doc_id: snapshot["clients"][0]["orders"][0]["delivery"]}
        assert client.post(url, json={"ids": [EMS]}).status_code == 422
        assert client.post(url, json={"ids": [doc_id] * 201}).status_code == 422
