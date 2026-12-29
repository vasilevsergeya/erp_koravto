"""Customer-visible texts approved for shipment replies and product links."""
from app.template_data.editions_0039 import approved_cards as previous_cards
from app.template_data.market_replies import card

T19 = """Hello!

Good news! Your order #[ORDER NUMBER] was shipped on [SHIP DATE] by [CARRIER].

Tracking number: [TRACKING NUMBER]

Track your parcel: [TRACKING LINK]

Please note that the delivery time may vary depending on customs clearance and the local delivery service in your country.

Thank you for your patience and for choosing CRDI.ONLINE!
"""
ORDER_LINKS = """You can order the available parts on our website using the links above: add the parts to your cart and enter your delivery address at checkout. If you prefer, tell us which parts you need, and we will send you a PayPal invoice."""
T88 = {
    "code": "T88",
    **card(
        title="Message not received — please send it again",
        kind="Сообщение не получено",
        mode="manual",
        when="Wazzup прислал заглушку, содержание сообщения неизвестно.",
        unless="Сообщение удалось прочитать в Wazzup.",
        body="""Hello!

Unfortunately, your message did not come through to us: we can see that something was sent, but not its content.

Could you please send it again as text? If it is about a part, please include the part number, or your VIN and the name of the part.
""",
    ),
}


def revise(record):
    if record["code"] == "T19":
        return {**record, "body": T19}
    if record["code"] == "T61":
        rows = record["body"].splitlines()
        first = next(i for i, line in enumerate(rows) if line.startswith("•"))
        rows[first:first + 1] = [
            "• [PART NUMBER] — [DESCRIPTION] — USD [PRICE], available from our suppliers in Korea",
            "[PRODUCT LINK]",
        ]
        return {**record, "body": "\n".join([*rows, ORDER_LINKS, ""])}
    return record


def approved_cards():
    return {**{k: revise(c) for k, c in previous_cards().items()}, "T88": T88}
