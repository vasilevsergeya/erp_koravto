"""Cases 298–309 plus the original multilingual fixture. Only invented inputs."""

import asyncio

from tests.sales_acceptance import CASES, run_case, run_live

VIN = "X" * 14 + "987"
EXAMPLES = [
    (f"Will 86511-2S000 fit my car? VIN {VIN}", "T77"),
    (f"86511-2S000 92101-2S000 58101-2SA70, VIN {VIN}, will they fit?", "T61"),
    (f"Price for 86511-2S000, VIN {VIN}", "T77"),
    ("Does this part fit a 2015 Sonata?", "T36"),
    (f"Will the fuel filler neck fit? VIN {VIN}", ""),
    ("https://korean.parts/p/global/products/000003 Will this fit?", "T56"),
    ("Will this used part fit my vehicle?", "T58"),
    ("¿Esta pieza le sirve a mi Tucson 2017?", "T36"),
    ("هل يناسب هذا الجزء سيارتي توسان؟", "T36"),
    (f"Подходит ли эта деталь для Sportage 2019? VIN {VIN}", ""),
    ("Passt das zu meinem Auto?", "T36"),
    ("Esta peça é compatível com o meu carro?", "T36"),
]
CHECKS = [
    dict(id=i, message=message, kind="template" if code else "human", codes=[code] if code else [])
    for i, (message, code) in enumerate(EXAMPLES, 298)
]


async def verify(case, adapter):
    result = await run_case(case, adapter)
    if case["id"] >= 298:
        result["pass"] &= result["compatibility"] == (case["id"] != 300)
        if not case["codes"]:
            result["pass"] &= result["reason"] == "missing_compatibility"
    if result["compatibility"]:
        result["pass"] &= result["outcome"] != "generate"
    return result


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_live(cases=CHECKS + CASES, runner=verify)))
