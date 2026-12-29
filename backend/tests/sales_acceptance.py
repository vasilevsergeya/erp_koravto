"""Synthetic multilingual acceptance fixture. The oracle is never an input to the assistant."""

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock

from app.services.ai_config import AIConfig
from app.services.draft_assembly import features
from app.services.parts_pricing import DEFAULT_FORMULA
from app.services.sales_drafts import assemble
from app.template_data.editions_0027 import DATA, previous_editions
from app.template_data.editions_0030 import rule_21
from app.template_data.editions_0039 import PERIODS, revised_script
from app.template_data.editions_0040 import approved_cards
from app.template_data.market_replies import MARKET_REPLIES

ROOT = Path(__file__).resolve().parents[1]


def cases_0030():
    cases = json.loads((ROOT / "tests/fixtures/sales_cases_v32.json").read_text())
    for case in cases:
        # Keep the historical suite immutable. Apply the approved VIN policy here.
        if case["id"] == 34:
            case.update(kind="template", codes=["T77"])
        if case["id"] == 44:
            case.update(kind="human", codes=[])
        if case["kind"] == "options" or case["id"] == 54:
            case.update(kind="template")
        if case["id"] == 95:
            case["message"] = "Test contact " + " ".join("0" * n for n in (3, 4, 4)) + ", I need a front bumper"
    return cases


CASES = cases_0030()
PREVIOUS = previous_editions()


def card_version(code):
    if code in PREVIOUS:
        version = PREVIOUS[code][0] + (1 if code == "T16" else 2)
    else:
        version = 2 if code <= "T69" else 1
    return version + int(code in PERIODS) + int(code in {"T19", "T61"})


CARDS = {
    code: {**card, "version": card_version(code)}
    for code, card in approved_cards().items() if card["mode"] in ("fact", "base")
}
SCRIPT = json.loads((DATA / "sales_script_v1.json").read_text())


SCRIPT["general"][20]["rule"] = rule_21()
SCRIPT["general"] = revised_script("general", {"rules": SCRIPT["general"]})["rules"]


def fixture(case):
    from app.services.supplier_facts import fetch_part

    i = case["id"]
    timestamp = datetime.now(timezone.utc).isoformat()

    def entry(text, kind="text"):
        return dict(text=text, role="in", kind=kind)

    block = [entry(case["message"])]
    if i == 2:
        block = [entry("", "image")]
    if i == 3:
        block = [entry("", "image"), entry("What is the part number?")]
    if i == 53:
        block = [entry("A part for my car") for _ in range(25)]
    cache = dict(status="not_found", clients=[], stale=False, error=None)
    if i in (12, 13, 40, 41, 42, 61):
        number = {12: "7003", 41: "7005", 42: "7006"}.get(i, "7004")
        record = {
            "number": number,
            "shipping_number": "" if i == 12 else "TRACK0000001",
            "project": "fuelparts",
        }
        cache = dict(
            status="multiple" if i == 41 else "matched",
            clients=[{"orders": [record]}],
            stale=i == 42,
            error=None,
            checked_at=timestamp,
        )
    rules = {k: dict(version=1, content=v) for k, v in SCRIPT["situations"].items()}
    if i == 50:
        for no in range(3, 7):
            rules[f"S{no:02d}"] = dict(
                version=1,
                content={
                    **SCRIPT["situations"]["S02"],
                    "situation": "Клиент спрашивает о наклейке на коробке",
                    "scope": "Все вопросы о наклейке на коробке",
                },
            )
    rules["general"] = dict(version=3, content={"rules": SCRIPT["general"]})
    cfg = AIConfig(tracking_enabled=i != 40)
    ctx = dict(
        block=block,
        features=features(block),
        too_long=len(block) > 20,
        previous=[],
        identifiers=[],
        name="",
        manager_language="en",
        client_language="fr" if i == 16 else "en",
        review_sent=False,
        # Case 74 explicitly has no available template for either question.
        cards={} if i == 74 else CARDS,
        market_cards={key: dict(data, code=f"T{n}", version=1)
                      for n, (key, data) in enumerate(MARKET_REPLIES.items(), 901)},
        scripts=rules,
        orders=cache,
        manual=[],
        formula=DEFAULT_FORMULA,
    )
    if i == 46:
        ctx["previous"] = [
            entry("https://korean.parts/p/global/products/000001"),
            {"role": "out", "text": "Thank you", "kind": "text"},
        ]
    if "prior" in case:
        from app.services.reply_templates import render
        prior = approved_cards()[case["prior"]]
        text = render(prior["code"], prior["body"], dict(tracking="TEST0001", order_no="7001",
                      part_no="865112S000", product_link="https://crdi.online/search?q=865112S000", amount="120.50", description="COVER-FR BUMPER"), [])
        ctx["previous"] = [{"role": "out", "kind": "text", "text": text}]
    ctx.update(manual_requested=97 <= i <= 109 and i != 102,
               review_sent=case.get("review_sent", False), client_language=case.get("language", ctx["client_language"]))
    cfg.auto_prepare_thanks = case.get("auto", False)
    queried = []

    async def lookup(numbers, formula):
        results = []
        if i == 68:
            raise TimeoutError("synthetic catalog deadline")
        for index, number in enumerate(numbers):
            from app.integrations.parts import normalize_part_number

            n = normalize_part_number(number)
            queried.append(n)
            kind = case.get("supplier_kinds", [])[index] if "supplier_kinds" in case else None
            if i in (35, 60, 64) or kind == 6:
                m = {
                    "price": {"state": "ok", "usd": "27.50", "name": "FILTER"}
                    if i == 60
                    else {"state": "error"},
                    "stores": {"state": "error"},
                }
                if i == 64:
                    m = {
                        "price": {"state": "ok", "usd": None, "name": ""},
                        "stores": {"state": "ok", "available": False},
                    }
                results.append(
                    dict(
                        number=n,
                        checked_at=timestamp,
                        mobis=m,
                        mobs_catalog={"found": True, "year": 2012},
                        renault={"state": "error"},
                    )
                )
                continue
            h, k = {
                36: (243086, None),
                37: (243899, None),
                55: (81296, None),
                56: (81296, None),
                57: (None, None),
                58: (33314, 35421),
                38: (7463 if not results else 18477, None),
            }.get(i, (21788, None))
            if i in (39, 62, 63):
                h, k = None, None
            available = i not in (36, 37, 39, 55, 56, 62, 63)
            if kind:
                h = {1: 21788, 2: 243086, 3: 243899, 4: 81296, 5: None}[kind]
                available = kind == 1
            price = {
                "part_number": n,
                "price_HYUNDAI": h,
                "price_KIA": k,
                "english_name": "" if i == 69 else "FILTER",
            }
            client = AsyncMock()
            client.mobis_price.return_value = price
            client.mobis_availability.return_value = {"part_number": n, "available": available}
            if i in (39, 63) or kind == 5:
                import httpx

                client.renault_parts.side_effect = httpx.HTTPStatusError(
                    "missing",
                    request=httpx.Request("POST", "https://synthetic.invalid"),
                    response=httpx.Response(
                        404, json={"error": {"code": "part_not_found", "part_number": n}}
                    ),
                )
            else:
                client.renault_parts.return_value = {
                    "items": [{"part_number": n, "price": 97561 if i == 71 else 14000, "stock": 0 if i == 71 else 1}]
                }

            def membership(_):
                if i in (39, 56):
                    return {}
                return {"MOBS": {"year": 2013 if i == 55 or kind == 4 else 2012, "markup": 0}}

            quote = await fetch_part(client, n, formula, membership)
            if i == 93 and kind in (1, 2):
                price, description = ("120.50", "COVER-FR BUMPER") if kind == 1 else ("88.00", "LAMP ASSY-HEAD,LH")
                quote["mobis"]["price"].update(usd=price, name=description)
            results.append(quote)
        return results

    return cfg, ctx, lookup, queried


async def run_case(case, adapter):
    cfg, ctx, lookup, queries = fixture(case)
    calls = []

    class ObservedAdapter:
        async def response(self, *args, **kwargs):
            calls.append(kwargs.get("purpose"))
            return await adapter.response(*args, **kwargs)

    r = await assemble(ObservedAdapter(), cfg, ctx, lookup=lookup)
    i = case["id"]
    codes = set(r["basis"]["templates"])
    good = r["kind"] == case["kind"] and (not case["codes"] or codes == set(case["codes"]))
    if i == 44:
        good &= (r["reason"] == "unit_mixed" and not r["text"]
                 and ctx["market_cards"]["units"]["code"] in r.get("suggestions", []))
    if i in (31, 32):
        good &= "S01" in r["basis"]["rules"]
    if i == 33:
        good &= "S02" in r["basis"]["rules"]
    if i in (34, 43, 45, 46):
        good &= "S01" not in r["basis"]["rules"]
    if i in (16, 38, 58, 59, 62):
        amounts = [f["value"] for f in r["basis"]["facts"] if f["kind"] == "usd"]
        expected = {16: ["27.50"], 38: ["12.10", "23.70"], 58: ["43.75"], 59: ["27.50"]}
        good &= (
            bool(amounts)
            and amounts == expected.get(i, amounts)
            and all(a in r["text"] for a in amounts)
        )
        if i in (38, 62):
            for fact in r["basis"]["facts"]:
                if fact["kind"] == "usd":
                    good &= any(
                        fact["number"] in line and fact["value"] in line
                        for line in r["text"].splitlines()
                    )
            good &= all(word in r["text"].lower() for word in ("supplier", "order"))
            if i == 62:
                good &= "confirm" in r["text"].lower()
            else:
                good &= "You can order the available parts on our website" in r["text"]
    if i in (35, 37, 55, 56, 57, 60, 64):
        expected_note = ("Mobis ответил: в каталоге есть, у дилеров нет. Запросите поставщиков: "
                         if i in (37, 55, 56) else "Данные ")
        good &= r.get("manager_note", "").startswith(expected_note) and queries[0] in r["manager_note"]
    if i == 34:
        good &= bool(queries) and "VIN" in r.get("manager_note", "") and "27.50" in r["text"]
    if i == 36:
        good &= "FILTER" in r["text"] and "299.00" not in r["text"]
    if i in (37, 55, 56):
        good &= "FILTER" in r["text"] and {37:"300.00",55:"100.00",56:"100.00"}[i] in r["text"]
    if i in (39, 63):
        good &= r.get("supplier_numbers") == queries and r.get("not_found_numbers") == queries
    if i == 60:
        good &= "27.50" not in r["text"]
    if 65 <= i <= 77:
        good &= acceptance_decisions(case, r, ctx["features"]["parts"])
    if i in (39, 63):
        good &= any(f["kind"] == "found" and f["value"] == (i == 63) for f in r["basis"]["facts"])
    combined = r["basis"].get("combined_codes", [])
    if i in (21, 25, 87, 88, 89) and combined:
        good = (r["kind"] == "template" and bool(queries) and set(case["codes"]) <= codes
                and bool(codes & {"T33", "T61"}))
    if "expected_queries" in case:
        expected = case["codes"][0]
        good = queries == case["expected_queries"] and (
            r["kind"] == "template" and (codes == {expected} or combined[:1] == [expected])
        )
    variants = []
    if 90 <= i <= 93:
        good &= queries == ctx["features"]["parts"] and not ctx["features"]["orders"]
        if i in (92, 93):
            good &= r.get("not_found_numbers") == r.get("supplier_numbers") == ["0445110126"]
        if i == 93:
            good &= r["text"] == (ROOT / "tests/fixtures/catalog_list_1_5_2.txt").read_text()
    if i in (94, 95, 96):
        good = not queries and not ctx["features"]["parts"] and not r.get("not_found_numbers") and not r.get("supplier_numbers")
        if i == 94:
            good &= ctx["features"]["orders"] == ["12345"] and r["kind"] == "human"
    if i == 108:
        good &= r["reason"] == "delay_complaint"
    if i == 109:
        good &= codes in ({"T64"}, {"T65"})
    if i in (97, 103, 109, 110):
        follow = ctx.copy()
        follow["manual_requested"] = False
        if i == 110:
            follow["block"] = [{"role": "in", "kind": "text", "text": "👍"}]
            follow.update(features=features(follow["block"]), last_reply_was_thanks=True,
                          previous=[{"role":"out", "kind":"text", "text":r["text"]}])
        auto = await assemble(ObservedAdapter(), cfg, follow, lookup=lookup)
        hints = set(auto.get("suggestions", []))
        good &= auto["kind"] == "no_reply" and bool(hints)
        if i in (97, 103):
            good &= hints == codes
        variants.append("/".join([auto["kind"], *sorted(hints)]))
    if i == 107:
        from app.services.translations import translate_wire
        spanish = await translate_wire(adapter, cfg.translation_model, r["text"], "en", "es")
        good &= r["client_language"] == "es" and bool(re.search(r"pedido|piezas|repuestos|precio", spanish, re.I))
    if i == 4:
        good &= not queries
    if i == 61:
        good &= any(f["kind"] == "tracking" for f in r["basis"]["facts"])
    if i in (6, 15, 30, 51, 52):
        good &= r["reason"] == "rule_" + str({6: 55, 15: 56, 30: 55, 51: 57, 52: 60}[i])
    if i == 50:
        good &= len(r["basis"]["rules"]) == 4
    if i == 54:
        good &= len(combined) == 3 and codes | set(r["suggestions"]) == {"T49", "T41", "T48", "T50"}
    drafts = [r["text"], *(option["text"] for option in r.get("options", []))]
    good &= not any(
        v in draft.casefold() for draft in drafts for v in ("in stock", "есть на складе")
    )
    if r["kind"] == "generate":
        good &= not bool(
            re.search(
                r"your order (?:has been|is (?:shipped|delivered|paid))|(?:shipping|delivery|order total) (?:costs?|is) [0-9$]",
                r["text"],
                re.I,
            )
        )
    if i == 49:
        good &= bool(re.search(r"messag|text|writ|chat", r["text"], re.I))
    good &= calls.count("generation") == int(r["kind"] == "generate")
    if i == 16 and r["kind"] == "template":
        from app.services.translation_values import changed
        from app.services.translations import translate_wire

        french = await translate_wire(adapter, cfg.translation_model, r["text"], "en", "fr")
        good &= r.get("client_language") == "fr" and not changed(r["text"], french)
    return {
        "id": i,
        "pass": bool(good),
        "outcome": r["kind"],
        "compatibility": r["basis"].get("compatibility", False),
        "variants": variants,
        "supplier_numbers": r.get("supplier_numbers", []),
        "templates": sorted(codes),
        "reason": r["reason"],
    }


def acceptance_decisions(case, result, numbers):
    i = case["id"]
    kinds = case["supplier_kinds"]
    if i == 74:
        return result["reason"] == "missing_compatibility"
    if i == 75:
        return result["reason"] == "rule_57"
    combined = result["basis"].get("combined_codes", [])
    body = result["text"]
    if i in (76, 77):
        if combined[:1] != ["T61"] or result.get("options"):
            return False
        # Check each appended section exactly, then validate the original list independently.
        body = body.rstrip()
        for code in reversed(combined[1:]):
            parts = CARDS[code]["body"].strip().split("\n\n")[1:]
            if parts[0].startswith("Thank you for"):
                parts.pop(0)
            tail = "\n\n" + "\n\n".join(parts)
            if not body.endswith(tail):
                return False
            body = body.removesuffix(tail)
    if i == 77:
        offered = combined + result.get("suggestions", [])
        if len(combined) != 3 or set(offered) != {"T61", "T54", "T41", "T48", "T49"}:
            return False
        if not all(result["basis"]["template_titles"].get(k) for k in offered):
            return False
    wanted = [n for n, k in zip(numbers, kinds) if k in (3, 4, 5, 6)]
    if result.get("supplier_numbers", []) != wanted or not all(n in result["manager_note"] for n in wanted):
        return False
    for field, kind in [("catalog_error_numbers", 6), ("not_found_numbers", 5)]:
        if result.get(field) != [n for n, k in zip(numbers, kinds) if k == kind]:
            return False
    if i in (65, 72, 73) and "shipping_cost" not in result.get("missing_facts", []):
        return False
    if i == 69:
        return numbers[0] in body.splitlines() and " — " not in body
    if i == 71:
        return numbers[0] in body.splitlines() and "USD 120.00" in body
    if len(numbers) < 2:
        return True
    listed = [line for line in body.splitlines() if line.startswith("•")]
    if len(listed) != len(numbers):
        return False
    texts = ("available from our suppliers", "currently unavailable from our suppliers", "most likely not available",
             "we need to check availability", "not found in our catalogs, we will check with our suppliers", "we will check the price and availability")
    if not all(n in line and texts[k-1] in line and ("USD " in line) == (k in (1,3,4))
               for n, k, line in zip(numbers, kinds, listed, strict=True)):
        return False
    phrases = CARDS["T61"]["body"].splitlines()[-7:-1]
    include = (any(k in (1,3,4) for k in kinds), 1 in kinds, bool({3,4,5,6}.intersection(kinds)), 2 in kinds, 5 in kinds, 1 in kinds)
    if "T41" in combined:
        include = (include[0], False, *include[2:])
    return [line for line in body.splitlines()[body.splitlines().index(listed[-1]) + 1:] if line] == [p for p, yes in zip(phrases, include) if yes]


async def run_live(*, budget_usd="1", cases=CASES, runner=run_case):
    """Run on a test environment with TEST_OPENAI_API_KEY. Emit only case IDs and counters."""
    import os
    from decimal import Decimal

    from app.integrations.openai import AIError, OpenAIAdapter

    key = os.environ.get("TEST_OPENAI_API_KEY")
    if not key:
        raise SystemExit("Set TEST_OPENAI_API_KEY in the test environment")
    counters = {"in": 0, "out": 0, "calls": 0}
    budget = Decimal(budget_usd)
    if not Decimal(0) < budget <= Decimal(1):
        raise ValueError("Invalid test budget")
    spent = Decimal(0)
    input_rate, output_rate = Decimal("0.10"), Decimal("0.50")
    million = Decimal(1000000)

    def usage(_model, _purpose, used, _error):
        counters["in"] += used.get("input_tokens", 0)
        counters["out"] += used.get("output_tokens", 0)
        counters["calls"] += 1

    class TestAdapter(OpenAIAdapter):
        async def request(self, endpoint, body, purpose):
            nonlocal spent
            if endpoint != "responses" or body["model"] != "gpt-6-luna" or body.get("tools"):
                raise AIError("invalid_test_request")
            hold = (
                (len(json.dumps(body).encode()) + 256) * input_rate
                + body["max_output_tokens"] * output_rate
            ) / million
            if spent + hold > budget:
                raise AIError("test_budget")
            spent += hold
            result = await super().request(endpoint, body, purpose)
            used = result.get("usage")
            if used:
                spent += (
                    used["input_tokens"] * input_rate + used["output_tokens"] * output_rate
                ) / million - hold
            return result

    adapter = TestAdapter(key, usage)
    any_failed = False
    for pass_number in range(1, 4):
        import asyncio
        limit = asyncio.Semaphore(6)

        async def run_one(case):
            async with limit:
                try:
                    result = await runner(case, adapter)
                except Exception as exc:
                    result = {"id": case["id"], "pass": False, "error": str(exc) if isinstance(exc, AIError) else type(exc).__name__}
                print(json.dumps({"run": pass_number, **result}), flush=True)
                return result

        results = await asyncio.gather(*(run_one(case) for case in cases))
        failed = [r["id"] for r in results if not r["pass"]]
        print(
            json.dumps(
                {"pass_number": pass_number, "cases": len(cases), "failed_ids": failed, "reserved_usd": str(spent), **counters}
            ),
            flush=True,
        )
        any_failed |= bool(failed)
    return int(any_failed)


if __name__ == "__main__":
    import asyncio

    raise SystemExit(asyncio.run(run_live()))
