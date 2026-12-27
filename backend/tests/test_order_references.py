"""Cases 271–283. Synthetic wording fragments and one recent test order."""

import pytest

from app.services.draft_assembly import features
from app.services.order_status import choose_order
from tests.test_order_status import record, snapshot


def choose(phrase, *orders, manual=()):
    facts = features([{"text": phrase, "kind": "text"}])
    return choose_order(snapshot(*orders), facts["orders"], manual, wording=facts["wording"])


@pytest.mark.parametrize(
    "phrase",
    ["order 3 days ago", "order 2 weeks ago", "order 10 days ago", "order 2 items",
     "заказ 5 дней назад", "pedido 2 semanas", "order 20 December", "заказ 20.12"],
    ids=[str(i) for i in range(271, 279)],
)
def test_implicit_recent_order(phrase):
    order = record()
    assert choose(phrase, order) == (order, "7001", "", "")
    assert choose(phrase, order, record(number="7002"))[2] == "ambiguous_order"


def test_279_known_number():
    order = record()
    assert choose("order 7001 status", record(number="7002"), order) == (order, "7001", "", "")


def test_280_no_reference():
    order = record()
    assert choose("my order?", order) == (order, "7001", "", "")


@pytest.mark.parametrize("phrase", ["order #8888", "order #12", "Order 12345 ?"], ids=["281", "282", "283"])
def test_missing_order(phrase):
    assert choose(phrase, record(), manual=["7001"])[2] == "missing_order"


@pytest.mark.parametrize(
    "phrase",
    ["order 1 hour", "order 3 months", "order 5 ago", "order 1000 pcs", "order 10 parts",
     "заказ 1 день", "заказ 2 дня", "заказ 3 недели", "заказ 5 шт.", "заказ 12 декабря",
     "pedido 3 días", "pedido 4 meses", "pedido 20 de diciembre", "commande 3 jours",
     "commande 2 semaines", "commande 4 mois", "commande 20 décembre", "order 20/12/2026"],
)
def test_quantities_and_dates_are_not_references(phrase):
    assert choose(phrase, record())[1] == "7001"


@pytest.mark.parametrize(
    "phrase",
    ["order #2 days", "заказ №2 дня", "order no. 2 days", "order number 1000 items",
     "заказ номер 2 месяца", "pedido nº 2 semanas", "order 3 days ago #12",
     "order 12", "order 12-34 parts", "commande A12 jours"],
)
def test_exact_references_still_block_fallback(phrase):
    assert choose(phrase, record())[2] == "missing_order"


def test_short_number_is_valid_without_a_quantity_or_date():
    order = record(number="12")
    assert choose("order 12 status", order, record())[0] == order
    assert choose("order 12 items", order, record())[2] == "ambiguous_order"
