"""Approved sales replies. New codes are editor templates, not hidden rule bindings."""

from app.template_data.market_replies import card

NEW_CARDS = {
    "T86": card(
        title="Other makes — parts for Korean vehicles only",
        kind="Ассортимент",
        mode="base",
        when="Клиент просит деталь для автомобиля не корейской марки или называет номер детали такой марки.",
        unless="Марка корейская, в сообщении есть номер, который знает каталог, оптовый запрос или спецтехника корейского производства.",
        body="""Hello!

Thank you for your inquiry.

We supply parts for Korean vehicles: Hyundai, Kia, Genesis, KGM (SsangYong), Renault Korea (Renault Samsung) and GM Korea (Chevrolet, Daewoo). Unfortunately, we cannot supply parts for other makes.

If you need a part for a Korean vehicle, please send us the part number, or your VIN and the name of the part, and we will check the price and availability.
""",
    ),
    "T87": card(
        title="Renault Korea — OEM part numbers needed",
        kind="Наличие и цена",
        mode="base",
        when="Клиент просит детали Renault Korea или Renault Samsung и не называет номеров деталей.",
        unless="Номера названы либо клиент спрашивает о двигателе или коробке.",
        body="""Hello!

Thank you for your inquiry.

Unfortunately, we cannot identify Renault Korea (Renault Samsung) part numbers by VIN.

Please send us the exact OEM part numbers of the parts you need, and we will check the price and availability.
""",
    ),
}


def selection_cards(previous):
    return {
        **previous,
        "T09": {**previous["T09"], "mode": "base"},
        **{code: {**template, "code": code} for code, template in NEW_CARDS.items()},
    }


def approved_cards():
    from app.template_data.editions_0040 import approved_cards as previous

    return selection_cards(previous())
