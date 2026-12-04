"""Translation acceptance on approved template bodies and synthetic manager phrases."""

from app.services.draft_assembly import template_reply, verified_order
from app.services.parts_pricing import SaleFormula
from tests.sales_acceptance import CASES, fixture

# Each item supplies both source languages. The same 40 situations are used in each direction.
PHRASES = [
    ("Итого 25 долларов.", "The total is 25 dollars."),
    ("Скидка составила 5 процентов.", "The discount was 5 percent."),
    ("Цена 12,50 евро за штуку.", "The price is 12.50 euros per item."),
    ("К оплате 42 USD.", "The amount due is USD 42."),
    ("Мы получили 20000 вон.", "We received 20000 won."),
    ("Заказ № 401 отправим через 3 дня.", "Order #401 will ship in 3 days."),
    ("Через 2 недели напомним о заказе № 402.", "In 2 weeks we will follow up on order #402."),
    (
        "Стоимость детали 15 долларов, доставки 8 долларов.",
        "The part costs 15 dollars and shipping costs 8 dollars.",
    ),
    (
        "Аванс 20 процентов, остаток 80 процентов.",
        "The deposit is 20 percent and the balance is 80 percent.",
    ),
    ("Деталей 3, общая сумма 75 долларов.", "There are 3 parts and the total is 75 dollars."),
    (
        "Дату изменили с 2026-12-10 на 2026-12-11.",
        "The date changed from 2026-12-10 to 2026-12-11.",
    ),
    ("Срок 24 часа.", "The deadline is 24 hours."),
    ("Подтвердите оплату заказа #403.", "Please confirm payment for order #403."),
    ("Цена за AB-100 составляет 68 USD.", "The price for AB-100 is USD 68."),
    ("Позиция XY-501 стоит 13,75 доллара.", "Item XY-501 costs 13.75 dollars."),
    ("Отправим 4 коробки через 5 дней.", "We will ship 4 boxes in 5 days."),
    ("За 7 дней цена снизилась на 3 процента.", "The price dropped by 3 percent in 7 days."),
    ("Платёж за заказ № 404 составляет 70 евро.", "The payment for order #404 is 70 euros."),
    ("Доставку на 2026-12-22 подтвердили.", "Delivery on 2026-12-22 has been confirmed."),
    ("Номер отслеживания TEST-901.", "The tracking number is TEST-901."),
    ("Доплата 9 USD, срок 6 дней.", "The surcharge is USD 9 and the lead time is 6 days."),
    ("Оплата в течение 48 часов.", "Payment is due within 48 hours."),
    ("Дата заказа 2026-11-30.", "The order date is 2026-11-30."),
    ("Габариты 10 × 20 × 30 см.", "The dimensions are 10 × 20 × 30 cm."),
    ("Масса 2,50 кг.", "The weight is 2.50 kg."),
    ("Нужно 18 деталей для заказа № 405.", "We need 18 parts for order #405."),
    ("Внесите 15 процентов до 2026-12-18.", "Please pay 15 percent by 2026-12-18."),
    ("Заказ № 406 разделён на 2 посылки.", "Order #406 is split into 2 parcels."),
    ("Осталось 2 дня до оплаты 65 долларов.", "There are 2 days left to pay 65 dollars."),
    ("Счёт в размере 35 фунтов готов.", "The invoice for 35 pounds is ready."),
    ("За 1 день соберём 9 деталей.", "We can prepare 9 parts in 1 day."),
    ("Нужно вернуть 11 евро за заказ № 407.", "We need to refund 11 euros for order #407."),
    (
        "Ссылка для позиции AB-502 — https://example.invalid/p/502.",
        "The link for AB-502 is https://example.invalid/p/502.",
    ),
    ("Заказ № 408 от 2026-12-01 готов.", "Order #408 dated 2026-12-01 is ready."),
    ("Резерв истекает через 72 часа.", "The reservation expires in 72 hours."),
    (
        "Сумма была 50 долларов, теперь 45 долларов.",
        "The amount was 50 dollars and is now 45 dollars.",
    ),
    ("Просим оплатить 1100 рублей.", "Please pay 1100 rubles."),
    ("Заказ № 409 подешевел на 7 процентов.", "Order #409 is 7 percent cheaper."),
    ("Проверьте два артикула AX-100 и AX-200.", "Please check the two items AX-100 and AX-200."),
    ("Доставка 12 долларов к 2026-12-20.", "Shipping costs 12 dollars for delivery by 2026-12-20."),
]


async def jobs():
    templates = []
    for case in CASES:
        if case["kind"] != "template":
            continue
        _, ctx, lookup, _ = fixture(case)
        card = ctx["cards"][case["codes"][0]]
        facts = (
            await lookup(ctx["features"]["parts"], SaleFormula.parse(ctx["formula"]))
            if card["code"] in {"T33", "T34", "T59", "T60"}
            else []
        )
        tracking, _ = verified_order(ctx["orders"], ctx["features"]["orders"], ctx["manual"])
        body = template_reply(card, facts[0] if facts else {}, tracking, ctx["name"])
        templates.append((case["id"], body))
    if len(templates) != 38 or len(PHRASES) != 40:
        raise ValueError("unexpected_suite_size")
    for run in range(1, 4):
        for number, body in templates:
            yield f"T{run}-{number}", "en", "ru", body
    for source, target in (("ru", "en"), ("en", "ru"), ("en", "fr"), ("en", "es")):
        for i, pair in enumerate(PHRASES, 1):
            yield f"{source}-{target}-{i}", source, target, pair[0 if source == "ru" else 1]
