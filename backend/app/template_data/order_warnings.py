"""Approved order warnings for invoices with a verified market mismatch risk."""

from app.template_data.market_replies import card

ORDER_WARNINGS = {
    "order_warning_market": card(
        title="Order — Korean-market version, please check",
        kind="Статус заказа",
        mode="fact",
        trigger="событие",
        when="в новом заказе клиента есть торпедо.",
        unless="клиент уже предупреждён в этом чате.",
        fact="1С",
        body="""Hello!

Thank you for your order #[ORDER NUMBER].

Please note one detail about your order.

• [PART NUMBER] — [DESCRIPTION]

This dashboard (crash pad) is the version made for the Korean domestic market. It may differ from the version for your market. For example, some Korean versions have no opening for the passenger airbag.

Please check with your local dealer by VIN that this part number is correct for your vehicle. Reply to this message to confirm it, or let us know if you would like to change the order.
""",
    ),
    "order_warning_rhd": card(
        title="Order — part for an LHD vehicle, please check",
        kind="Статус заказа",
        mode="fact",
        trigger="событие",
        when=(
            "новый заказ едет в страну с левосторонним движением, в нём есть деталь, которая "
            "зависит от стороны руля."
        ),
        unless="клиент уже предупреждён в этом чате.",
        fact="1С",
        body="""Hello!

Thank you for your order #[ORDER NUMBER].

Please note one detail about your order.

• [PART NUMBER] — [DESCRIPTION]

Vehicles in South Korea are left-hand drive (LHD), and this part is made for LHD vehicles. For a right-hand drive (RHD) vehicle it may be different and may not fit.

Please check with your local dealer by VIN that this part number is correct for your vehicle. Reply to this message to confirm it, or let us know if you would like to change the order.
""",
    ),
}
