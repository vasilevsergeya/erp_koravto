from types import SimpleNamespace

from app.services.customer_orders import count_from_snapshots, eligible_total


def test_unknown_and_legacy_orders():
    assert eligible_total({}, ["manual"]) is None
    numbers = ["001", "002", "003", "004", "005"]
    assert eligible_total({"a": {"realizations": numbers}}, []) == 5
    details = [{"number": number} for number in numbers]
    assert eligible_total({"a": {"realizations": numbers, "orders": details}}, ["001"]) == 5
    assert eligible_total({"a": {"realizations": []}}, []) == 0


def test_optional_order_flags_and_inconsistent_details():
    account = {
        "realizations": ["1", "2", "3"],
        "orders": [
            {"number": "1", "fully_returned": True},
            {"number": "2", "cancelled": True},
            {"number": "3", "fully_returned": False},
        ],
    }
    assert eligible_total({"a": account}, ["1", "2"]) == 1
    assert eligible_total({"a": {"realizations": ["1"], "orders": []}}, []) is None


def test_dedup_orders_returns_and_cancellations():
    def snapshot(cancelled=False, returned=False):
        return {
            "realizations": ["X"],
            "orders": [
                {
                    "number": "X",
                    "order_id": "same",
                    "cancelled": cancelled,
                    "fully_returned": returned,
                }
            ],
        }

    assert eligible_total({"a": snapshot(), "b": snapshot()}, ["X", "Y", "Y"]) == 2
    assert eligible_total({"a": snapshot(cancelled=True)}, ["X"]) == 0
    assert eligible_total({"b": snapshot(returned=True)}, ["X"]) == 0


def _account(*orders):
    return {"realizations": [o["number"] for o in orders], "orders": list(orders)}


def test_email_and_whatsapp_share_an_invoice_without_ids():
    order = {"number": "#42", "number_1c": "ТЕСТ-000001", "date": "2025-11-12"}

    def dialog(channel, value):
        return SimpleNamespace(
            chat_type=channel,
            chat_id=value,
            phone=value if channel == "whatsapp" else "",
            onec_phone=value,
            onec_config="config",
            onec_checked_at=True,
            onec_clients=[_account(order)],
            order_numbers=[],
        )

    mail = dialog("email", "buyer@example.org")
    chat = dialog("whatsapp", "12025550123")
    profile = SimpleNamespace(order_numbers=[])
    assert count_from_snapshots(profile, [mail, chat], [], "config") == 1
    assert count_from_snapshots(profile, [chat, mail], [], "config") == 1
    mail.order_numbers = [" #42 ", " тест-000001 ", "OTHER"]
    assert count_from_snapshots(profile, [mail, chat], [], "config") == 2
    assert count_from_snapshots(profile, [mail, chat], [], "old-config") is None


def test_snapshot_links_and_manual_numbers_respect_exclusions():
    profile = SimpleNamespace(order_numbers=["X"])
    account = _account({"number": "X", "number_1c": "А-000001"})
    link = SimpleNamespace(account_id="one", snapshot=account, excluded=False)
    assert count_from_snapshots(profile, [], [link], "config") == 1
    link.excluded = True
    assert count_from_snapshots(profile, [], [link], "config") is None
    link.excluded = False
    link.snapshot = None
    assert count_from_snapshots(profile, [], [link], "config") is None


def test_invoice_number_preserves_prefix_and_year_and_distinguishes_channel_duplicates():
    first = {"number": "#42", "number_1c": "А-000001", "date": "2025-11-12"}
    second = {**first, "number_1c": "Б-000001"}
    third = {**first, "date": "2026-01-03"}
    account = _account(first, second, third)
    assert eligible_total({"phone": account, "mail": account}, []) == 3


def test_invoice_sources_with_missing_dates_or_partial_ids():
    order = {"number": "X", "number_1c": "А-000002"}
    dated = {**order, "date": "2025-03-10", "order_id": "id", "number": "#42"}
    accounts = {
        "mail": _account(order),
        "phone": _account(dated),
        "link": _account({"number": "alt", "order_id": "id"}),
    }
    assert eligible_total(accounts, []) == 1
    assert eligible_total(dict(reversed(list(accounts.items()))), []) == 1
    assert eligible_total({"a": _account(order), "b": _account(order)}, []) == 1
    legacy = _account({"number": "X", "number_1c": " "})
    assert eligible_total({"a": legacy, "b": legacy}, []) == 2


def test_cancelled_and_returned_invoice_cannot_be_readded_by_another_channel():
    order = {"number": "#42", "number_1c": "А-000003"}
    for flag in ("cancelled", "fully_returned"):
        excluded = _account({**order, flag: True})
        active = _account(order)
        for a, b in ((excluded, active), (active, excluded)):
            assert eligible_total({"a": a, "b": b}, ["#42", "А-000003"]) == 0
