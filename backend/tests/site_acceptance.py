"""Cases 158–164. Synthetic inputs only, no real customer, order or supplier fixtures."""

import asyncio

from app.services.dialog_languages import profile_language
from app.services.draft_assembly import classify
from app.services.sales_drafts import assemble
from tests.sales_acceptance import fixture, run_live

INTRO = "Hello KORAVTO, I have a question."
USED = "Hello KORAVTO, I have a question regarding used parts from Korea."
FORM = INTRO + "\n\nOrder number (if applicable): \nPart number / VIN:"
VIN = "X" * 14 + "123"
SPANISH = "¿Me pueden ayudar con el pedido?"
ORDER = FORM.replace("applicable): ", "applicable): 7328") + "\nWhen will it ship?"
SITE_CASES = [
    dict(id=i, message=body)
    for i, body in enumerate(
        (FORM, INTRO, USED, FORM + " 97341-26100", FORM + " " + VIN, ORDER, FORM + "\n" + SPANISH),
        158,
    )
]


async def run_site_case(case, adapter):
    i = case["id"]
    cfg, ctx, lookup, queries = fixture(case)
    f = ctx["features"]
    language = profile_language(case["message"])
    ctx["client_language"] = language or "en"
    if f["empty_site"]:
        # Production skips classification here. Exercise the real model separately on
        # the exact form as well, without allowing its guess to select the answer.
        decision = await classify(
            adapter, cfg.classifier,
            {key: ctx[key] for key in ("block", "previous", "identifiers", "features")},
            ctx["cards"], {k: v for k, v in ctx["scripts"].items() if k != "general"},
        )
        if decision is None:
            return {"id": i, "pass": False, "error": "invalid_classification"}
    result = await assemble(adapter, cfg, ctx, lookup=lookup)
    codes = list(result["basis"]["templates"])
    passed = result["reason"] != "invalid_classification"
    if i <= 160:
        manual = await assemble(adapter, cfg, {**ctx, "manual_requested": True}, lookup=lookup)
        passed &= (language is None and not queries and result["kind"] == "template"
                   and codes == ["T72" if i == 160 else "T32"] and manual == result)
    elif i == 161:
        passed &= f["only_parts"] and codes == ["T33"] and queries == ["9734126100"]
    elif i == 162:
        passed &= (f["vins"] == [VIN] and not queries and not codes
                   and result["reason"] == "missing_compatibility")
    elif i == 163:
        passed &= f["orders"] == ["7328"] and not queries
    elif i == 164:
        passed &= language == profile_language(SPANISH) == "es" and profile_language(FORM) is None
    return {"id": i, "pass": passed, "kind": result["kind"], "codes": codes,
            "reason": result["reason"], "language": language}


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_live(cases=SITE_CASES, runner=run_site_case)))
