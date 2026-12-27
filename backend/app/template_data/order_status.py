"""Replies for order inquiries, selected only from confirmed 1C facts."""

from app.template_data.market_replies import card

EXCEPTIONS = "отмена, возврат, удержание, ожидание доплаты или жалоба на задержку."

ORDER_STATUS = {
    "order_processing": card(
        title="Order status — parts have not arrived yet",
        kind="Статус заказа",
        mode="fact",
        when=(
            "клиент спрашивает о заказе, заказ не отправлен, на склад ещё ничего не пришло, "
            "срок по разделу 7 не вышел."
        ),
        unless=EXCEPTIONS,
        fact="1С",
        body="""Hello!

Thank you for your message.

Your order #[ORDER NUMBER] is being processed. The parts have not arrived at our warehouse yet. We order parts from our suppliers in Korea after the order is paid, and it normally takes 5–10 business days for them to reach our warehouse.

We will send you the tracking number as soon as the order is shipped.
""",
    ),
    "order_partial": card(
        title="Order status — part of the order has arrived",
        kind="Статус заказа",
        mode="fact",
        when="заказ не отправлен, часть позиций принята на склад.",
        unless=EXCEPTIONS + " Истёк обычный срок заказа.",
        fact="1С",
        body="""Hello!

Thank you for your message.

Here is the current status of your order #[ORDER NUMBER].

Already at our warehouse:
• [PART NUMBER] — [DESCRIPTION]

Still on the way from our suppliers:
• [PART NUMBER] — [DESCRIPTION]

We will ship the order as soon as the remaining parts arrive, and send you the tracking number.
""",
    ),
    "order_ready": card(
        title="Order status — all parts have arrived",
        kind="Статус заказа",
        mode="fact",
        when=(
            "заказ не отправлен, все позиции приняты на склад либо статус «Упакован» или "
            "«Готов к отправке»."
        ),
        unless=EXCEPTIONS,
        fact="1С",
        body="""Hello!

Thank you for your message.

Good news! All parts for your order #[ORDER NUMBER] have arrived at our warehouse. We are preparing the shipment and will send you the tracking number as soon as the order is shipped.
""",
    ),
}
