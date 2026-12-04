from app.services.customer_orders import eligible_total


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
