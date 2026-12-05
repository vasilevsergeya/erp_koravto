import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, localcontext
from pathlib import Path

FORMULA_KEY = "pricing.mobis_usd_formula"
DEFAULT_FORMULA = "0.00123 * W + 6.15 * EXP(-W / 10000)"
_NUMBER = r"([0-9]{1,12}(?:[.,][0-9]{1,12})?)"
_FORMULA = re.compile(
    rf"{_NUMBER}\s*\*\s*W\s*\+\s*{_NUMBER}\s*\*\s*EXP\s*"
    rf"\(\s*-\s*W\s*/\s*{_NUMBER}\s*\)",
    re.IGNORECASE | re.ASCII,
)


@dataclass(frozen=True)
class SaleFormula:
    rate: Decimal
    premium: Decimal
    scale: Decimal

    @classmethod
    def parse(cls, expression: str) -> "SaleFormula":
        match = _FORMULA.fullmatch(expression.strip())
        if not match:
            raise ValueError("Используйте форму A * W + B * EXP(-W / C).")
        rate, premium, scale = (Decimal(n.replace(",", ".")) for n in match.groups())
        if rate <= 0 or scale <= 0:
            raise ValueError("Коэффициент при W и делитель экспоненты должны быть больше нуля.")
        return cls(rate, premium, scale)

    def sale_usd(self, won: int | Decimal | None) -> str | None:
        if won is None or won <= 0:
            return None
        with localcontext() as context:
            context.prec = 50
            w = Decimal(won)
            value = self.rate * w + self.premium * (-w / self.scale).exp()
            return str(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


CATALOG = Path("/data/nomenclature/catalog.sqlite")


def catalog_articles(number):
    """Read both supplier rows in a single read-only catalog snapshot."""
    with closing(sqlite3.connect(CATALOG.as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
        rows = db.execute(
            "SELECT nomenclature_type, newest_year, extra_markup_krw FROM articles "
            "WHERE part_number=? AND nomenclature_type IN ('MOBS','RENAULT')",
            (number,),
        ).fetchall()
    result = {}
    for kind, year, markup in rows:
        if type(markup) is not int:
            raise ValueError("invalid_catalog_markup")
        if kind == "MOBS" and year not in (None, ""):
            year = int(year)
            if not 1900 <= year <= 2100:
                raise ValueError("invalid_model_year")
        result[kind] = {"year": year or None, "markup": markup}
    return result


def amount_usd(formula, raw, markup):
    if raw in (None, ""):
        return None
    won = Decimal(str(raw))
    if not won.is_finite() or won < 0 or won > 10**18:
        raise ValueError("invalid_supplier_price")
    return formula.sale_usd(won + markup) if won > 0 else None
