"""Combine approved English replies without changing the contents of lists or slots."""

import re

from app.services.reply_text import strip_greetings

CATALOG = {"T33", "T34", "T59", "T60", "T61", "T62", "T63", "T77"}
ORDER = {"T19", "T83", "T84", "T85"}
REQUEST = ("T36", "T58", "T35", "T29", "T32")
COURTESY = {"T64", "T65", "T66", "T67", "T68", "T69", "T71"}
PREPARATION = {
    "T61": "We order available parts",
    "T33": "We order the part from our suppliers",
    "T77": "We order the part from our suppliers",
}
INTRO = re.compile(r"Thank you for\b(?!.*[.!?]\s+\S)[^\n]*", re.I)


def choose_templates(codes: list[str], status_code: str | None = None) -> tuple[list[str], list[str]]:
    """Apply exclusions before the three-card limit. Keep question order within each group."""
    request = next((code for code in REQUEST if code in codes), None)
    unique = list(dict.fromkeys(codes))
    if set(unique) <= COURTESY:
        return unique[:1], unique[1:]
    deferred = ["T41"] if "T19" in unique and "T41" in unique else []

    def priority(code: str) -> int:
        if code == "T70":
            return 0
        if code in CATALOG:
            return 1
        if code in ORDER or code == status_code:
            return 2
        return 3

    ordered = sorted(
        (code for code in unique
         if code not in COURTESY and code not in deferred
         and (code not in REQUEST or code == request)),
        key=priority,
    )
    return ordered[:3], deferred + ordered[3:]


def combined_text(replies: list[dict[str, str]]) -> str:
    if len(replies) == 1:
        return replies[0]["text"]
    has_period = any(item["code"] == "T41" for item in replies)
    paragraphs: dict[str, None] = {}
    closings: dict[str, None] = {}
    for index, item in enumerate(replies):
        body = item["text"].strip()
        if index:
            # A personalized greeting can include more than three words or punctuation.
            body = re.sub(r"^Hello(?: [^\n]+)?!(?:\r?\n|$)", "", body)
            body = strip_greetings(body)
        # One newline can separate a catalog row from its link or two items of a list.
        parts = re.split(r"\n[ \t\r]*\n(?:[ \t\r]*\n)*", body)
        if parts[-1].startswith("Thank you for your patience"):
            closings[parts.pop()] = None
        if index and parts and INTRO.fullmatch(parts[0]):
            parts.pop(0)
        period = PREPARATION.get(item["code"]) if has_period else None
        for part in parts:
            if part and not (period and part.startswith(period)):
                paragraphs[part] = None
    return "\n\n".join([*paragraphs, *closings]) + "\n"
