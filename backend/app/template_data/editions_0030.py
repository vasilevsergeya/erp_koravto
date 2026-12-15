"""Approved texts. The file is the byte-for-byte export, without formatting changes."""

import json

from app.template_data.editions_0027 import DATA, new_cards, previous_editions

WORD_CHANGES = set(
    "T02 T05 T19 T32 T33 T34 T35 T37 T38 T44 T45 T46 T47 T54 T59 T60 T61 T62 T63".split()
)


def changes():
    return {
        c["code"]: c
        for c in json.loads((DATA / "replies_2026-12-15.json").read_text(encoding="utf-8"))
    }


def approved_cards():
    previous = new_cards(previous_editions())
    return {k: {**previous.get(k, {}), **change} for k, change in changes().items()}


def rule_21():
    return (DATA / "rule_21_0030.txt").read_text(encoding="utf-8").rstrip("\n")
