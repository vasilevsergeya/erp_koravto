"""Measure provider line breaks before and after the normal translation path."""
import asyncio
import json
import os

from app.integrations.openai import OpenAIAdapter, output_json
from app.services.draft_assembly import template_reply
from app.services.reply_templates import render
from app.services.sales_drafts import assemble
from app.services.supplier_facts import CatalogAnswer, CatalogKind
from app.services.translations import translate_wire
from tests.sales_acceptance import CASES, PREVIOUS, ROOT, fixture, new_cards


def examples():
    cards = new_cards(PREVIOUS)
    part = CatalogAnswer("865112S000", CatalogKind.AVAILABLE, "120.50", "COVER-FR BUMPER")
    second = CatalogAnswer("0445110126", CatalogKind.NOT_FOUND)
    rows = [[{"part_no": "865112S000", "description": "COVER-FR BUMPER"}],
            [{"part_no": "921012S000", "description": "LAMP ASSY-HEAD,LH"}]]
    return {
        "T33": template_reply(cards["T33"], [part], {}, ""),
        "T39": render("T39", cards["T39"]["body"], {"order_no":"7001"}, rows),
        "T61": (ROOT / "tests/fixtures/catalog_list_1_5_2.txt").read_text(),
        "T62": template_reply(cards["T62"], [second], {}, ""),
        **{k:template_reply(v, [], {}, "") for k,v in cards.items() if v["kind"] == "Благодарность"},
    }


def breaks(value):
    return [i for i, line in enumerate(value.splitlines()) if not line.strip()]


async def main():
    key = os.environ["TEST_OPENAI_API_KEY"]
    adapter = OpenAIAdapter(key, lambda *_: None)
    samples = examples()

    class Observed:
        async def request(self, *args):
            response = await adapter.request(*args)
            self.raw = output_json(response["output"])["text"]
            return response

    for code in ("T33", "T39", "T61"):
        for target in ("ru", "es", "ar"):
            observed = Observed()
            source = samples[code]
            result = await translate_wire(observed, "gpt-6-luna", source, "en", target)
            status = "preserved" if breaks(source) == breaks(observed.raw) else "restored"
            if breaks(result) != breaks(source):
                status = "mismatch"
            print(json.dumps(dict(code=code, target=target, status=status)), flush=True)
    config, ctx, lookup, _ = fixture(CASES[61])
    r = await assemble(adapter, config, ctx, lookup=lookup)
    print(json.dumps({"renault": r["text"], "kind": r["kind"]}), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
