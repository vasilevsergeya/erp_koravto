"""Preparation periods. Earlier exports remain reproducible for installs and rollback."""

import json
import re
from copy import deepcopy

from app.services.sales_script import FIELDS
from app.template_data.editions_0027 import DATA
from app.template_data.editions_0030 import approved_cards as previous_cards
from app.template_data.order_status import ORDER_STATUS as previous_order_status

CHANGES = json.loads((DATA / "replies_2026-12-27.json").read_text(encoding="utf-8"))
PERIODS = {
    key: (change["before"], change["after"])
    for change in CHANGES
    for key in change.get("templates", change.get("rules"))
}
PREPARATION = re.compile(
    r"\b(?:preparation|processing|receiving the parts|подготовк\w*|на склад\w*)\b", re.I
)
RECEIPT = re.compile(
    r" (?:for (?:the parts|them) )?to (?:arrive at our warehouse|reach our warehouse|receive the part)",
    re.I,
)
AFTER_SHIPMENT = re.compile(
    r" (?:after (?:shipment|dispatch|we ship|shipping)|in transit|for delivery|после отправки)", re.I
)
DELIVERY = re.compile(r"\b(?:delivery|shipping|transit|доставк\w*|после отправки)\b", re.I)


def revise(value, key=None, *, spans=None):
    """Match the approved span, leaving a separate shipping estimate untouched."""
    for change in CHANGES:
        before, after = change["before"], change["after"]
        known = PERIODS.get(key) == (before, after)
        if before not in value:
            continue

        def replace(match):
            clause = re.split(r"[.?!;\n,]", value[:match.start()])[-1]
            if not RECEIPT.match(value, match.end()):
                if DELIVERY.search(clause) or AFTER_SHIPMENT.match(value, match.end()):
                    return before
                if not PREPARATION.search(clause) and not (known and value.count(before) == 1):
                    return before
            if spans is not None:
                spans.append((match.start(), before, after))
            return after

        value = re.sub(r"(?<![\w/–-])" + re.escape(before) + r"\b", replace, value)
    return value


def revised_script(code, content):
    result = deepcopy(content)
    if code == "general":
        for rule in result["rules"]:
            rule["rule"] = revise(rule["rule"], rule["number"])
    else:
        for field in FIELDS:
            result[field] = revise(result[field])
    return result


def revised_cards(cards):
    return {key: {**card, "body": revise(card["body"], key)} for key, card in cards.items()}


def approved_cards():
    return revised_cards(previous_cards())


ORDER_STATUS = revised_cards(previous_order_status)
