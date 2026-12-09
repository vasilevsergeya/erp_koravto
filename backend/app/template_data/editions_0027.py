"""Approved changes for revision 0027. Historical seed files stay immutable."""
import json
import re
from pathlib import Path

DATA = Path(__file__).parent
LIST = re.compile(r"^(?:•|\d+\. )")


def paragraphs(body):
    lines = body.rstrip("\n").split("\n")
    if any(not line.strip() for line in lines):
        return body
    result = []
    for index, line in enumerate(lines):
        if index:
            previous = lines[index - 1]
            together = (
                previous == "Hello!" or previous.endswith(":")
                or (LIST.match(previous) and LIST.match(line))
                or line.startswith("Price:")
                or (previous.startswith("Price:") and line.startswith("Listing with actual photos:"))
                or (previous.startswith("Trustpilot:") and line.startswith("Google:"))
            )
            if not together:
                result.append("")
        result.append(line)
    return "\n".join(result) + "\n"


def previous_editions():
    cards = {}
    for filename in ("replies_v1", "replies_v32_changes", "replies_decisions_26_28"):
        for card in json.loads((DATA / (filename + ".json")).read_text()):
            code = card["code"]
            version = cards[code][0] + 1 if code in cards else 1
            cards[code] = (version, card)
    return cards


def new_cards(previous):
    cards = {code: {**card, "body": paragraphs(card["body"])} for code, (_, card) in previous.items()}
    for card in json.loads((DATA / "replies_decisions_30_32.json").read_text()):
        cards[card["code"]] = card
    return cards
