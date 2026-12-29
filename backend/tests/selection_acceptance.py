"""Synthetic sales follow-ups. Only the optional classifier run uses the test adapter."""

import asyncio

from app.models import now
from app.services.sales_drafts import assemble
from app.template_data.editions_0041 import approved_cards
from tests.sales_acceptance import fixture, run_live

VIN = "X" * 14 + "987"
NUMBERS = ["SX70100001", "SX70200002", "SX70300003"]
BAGS = ["AB80100001", "AB80200002", "AB80300003"]
PAD = "581012SA70"
REN = "963744059R"
OFFER = "\n".join(f"• {n} — FILTER — USD 15.00, available from our suppliers in Korea" for n in NUMBERS)
SINGLE = f"{NUMBERS[0]} — FILTER\nPrice: USD 15.00, excluding shipping and import duties."
MESSAGES = [
    "Too expensive, I'll pass. Thanks for your time!",
    "No, I don't need it anymore.",
    "That is too expensive.",
    "Is 360 for the camera only? Too expensive, I’ll pass, thanks.",
    "I'll take items 1 and 2, how do I order?",
    "OK, I want to buy it.",
    "Can I pay by card without PayPal?",
    "Can you send me real photos of 97179-3E000 before I order?",
    "Could you send me real photos of 97179-3E000 before I order?",
    "https://korean.parts/p/global/products/test-part Please send me more photos.",
    "I need a radar sensor for VW Touareg 2016, part number 7P6 907 561 C.",
    "Glass run channel for Mitsubishi Pajero",
    "Front bumper for Chevrolet Cruze 2012",
    "Brake pads for Toyota Camry, 58101-2SA70",
    f"Maintenance kit for Renault Samsung SM6 2023, VIN {VIN}",
    f"Renault Arkana mirror cover {REN}, price?",
    "Price and delivery to USA for " + ", ".join(BAGS) + "?",
    f"Prices for {BAGS[0]} and {PAD}, please.",
    "Airbag control unit 95910-AA012 price?",
    f"VIN {VIN}. How much are the front shock absorbers and shipping to Riyadh?",
    f"VIN {VIN}. Will the fuel filler neck fit?",
    "Es demasiado caro, no voy a comprarlo. Muchas gracias.",
    "No, ya no lo necesito.",
    "Es muy caro.",
    "غالي جداً، لن أشتريه. شكراً على وقتكم.",
    "لا، لم أعد أحتاجه.",
    "السعر مرتفع جدا.",
]
CASES = [dict(id=i, message=body) for i, body in enumerate(MESSAGES, 401)]


def scenario(case):
    i = case["id"]
    cfg, ctx, _, queried = fixture(case)
    ctx["cards"] = {
        code: {**card, "version": 1}
        for code, card in approved_cards().items() if card["mode"] in ("fact", "base")
    }
    if i in (401, 402, 403, 404, 405, 406, 422, 423, 424, 425, 426, 427):
        prior = {405: OFFER, 406: SINGLE}.get(i, "The camera is available for USD 360.")
        ctx["previous"] = [dict(role="out", kind="text", text=prior)]
    if i == 409:
        ctx["orders"] = dict(status="matched", clients=[{"orders": [{"status": "Ждем товары"}]}])
    ctx["part_catalog"] = {}

    async def lookup(numbers, formula):
        queried.extend(numbers)
        quotes = []
        for n in numbers:
            name = {
                PAD: "BRAKE PAD SET",
                "95910AA012": "AIR BAG CONTROL UNIT",
                BAGS[0]: "MODULE ASSY-AIR BAG",
                BAGS[1]: "DRIVER AIRBAG",
                BAGS[2]: "AIR BAG MODULE",
            }.get(n, "FILTER")
            supplier = dict(
                price=dict(state="ok", usd="20.00", name=name),
                stores=dict(state="ok", available=True),
            )
            quote = dict(
                number=n, checked_at=now().isoformat(), mobis=supplier,
                site_url=f"https://crdi.online/products/test-{n.lower()}", site_usd="20.00",
            )
            if n == REN:
                supplier["price"].update(usd=None, name="")
                supplier["stores"].update(available=False)
                quote.update(mobs_catalog={"found": False},
                             renault=dict(state="ok", usd="20.00", available=True))
            quotes.append(quote)
        return quotes

    return cfg, ctx, lookup, queried


def check(i, reply, queried):
    codes = set(reply["basis"]["templates"])
    reason = reply["reason"]
    suggestions = reply.get("suggestions", [])
    text = "\n".join([reply["text"], *(r["text"] for r in reply.get("options", []))])
    note = reply.get("manager_note", "")
    if i in (401, 422, 425):
        return codes == {"T66"} and reply["kind"] == "template"
    if i in (402, 423, 426):
        return reason == "declined" and "T66" in suggestions and not text
    if i in (403, 424, 427):
        return reason == "price_objection" and not text
    if i == 404:
        return codes == {"T66"} and bool(reply.get("uncovered"))
    if i in (405, 406):
        expected = NUMBERS[:2] if i == 405 else NUMBERS[:1]
        return (queried == expected and codes == ({"T61"} if i == 405 else {"T33"})
                and all(f"/products/test-{n.lower()}" in text for n in expected)
                and "Клиент готов заказать" in note and "Цена изменилась" in note)
    if i == 407:
        return codes == {"T49"}
    if i == 408:
        return codes == {"T09"} and not queried
    if i == 409:
        return reason == "photo_order" and "T09" in suggestions and not text
    if i == 410:
        return "T09" not in codes and reason != "invalid_classification"
    if i in (411, 412):
        return codes == {"T86"} and not reply.get("supplier_numbers") and not note
    if i == 413:
        return "T86" not in codes and reason != "invalid_classification"
    if i == 414:
        return codes == {"T33"} and queried == [PAD]
    if i == 415:
        return codes == {"T87"} and not queried
    if i == 416:
        return queried == [REN] and REN in text and "20.00" in text and "T87" not in codes
    if i == 417:
        return codes == {"T46"} and "USD" not in text and all(n in note for n in BAGS)
    if i == 418:
        return codes == {"T33", "T46"} and PAD in text and BAGS[0] not in text and BAGS[0] in note
    if i == 419:
        return "T46" not in codes and reason != "invalid_classification"
    if i == 420:
        return reason == "vin_lookup" and "T43" in suggestions and not text
    if i == 421:
        return reason == "missing_compatibility" and not text
    raise AssertionError(i)


async def run_case(case, adapter):
    cfg, ctx, lookup, queried = scenario(case)
    reply = await assemble(adapter, cfg, ctx, lookup=lookup)
    return {
        "id": case["id"], "pass": check(case["id"], reply, queried),
        "kind": reply["kind"], "reason": reply["reason"],
        "templates": list(reply["basis"]["templates"]),
    }


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_live(cases=CASES, runner=run_case)))
