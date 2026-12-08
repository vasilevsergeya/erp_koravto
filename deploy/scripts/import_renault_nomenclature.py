"""Import saved Renault EPC cards into the existing, typed ERP catalog."""

import argparse
import math
import sqlite3
import sys
from contextlib import closing
from pathlib import Path


def cube_side(volume):
    if volume is None:
        return None
    if volume < 0 or not math.isfinite(volume):
        raise ValueError("Invalid EPC volume")
    return math.cbrt(volume)


def import_renault(catalog: Path, source: Path):
    with closing(sqlite3.connect(catalog.resolve().as_uri() + "?mode=rw", uri=True, timeout=60)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("ATTACH ? AS epc", (source.resolve().as_uri() + "?mode=ro",))
        db.create_function("cube_side", 1, cube_side, deterministic=True)
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TEMP TABLE fitment (
                    part_number TEXT NOT NULL COLLATE NOCASE, model_id INTEGER NOT NULL,
                    PRIMARY KEY (part_number, model_id)
                ) WITHOUT ROWID
            """)
            # A missing model must fail the import: the LEFT JOIN produces a NULL model_id.
            db.execute("""
                INSERT INTO fitment
                SELECT DISTINCT d.part_no, m.id FROM epc.details d
                JOIN json_each(d.evidence, '$.models') j
                LEFT JOIN models m ON m.brand='Renault Samsung' AND m.model_code=trim(j.value)
            """)
            expected = db.execute("SELECT COUNT(*) FROM epc.details").fetchone()[0]
            grouped = db.execute("SELECT COUNT(DISTINCT part_number) FROM fitment").fetchone()[0]
            if not expected or grouped != expected:
                raise ValueError("Missing or ambiguous Renault article/model data")
            if not any(r[1]=="stock_qty" for r in db.execute("PRAGMA table_info(articles)")):
                db.execute("ALTER TABLE articles ADD COLUMN stock_qty INTEGER CHECK(stock_qty>=0)")
            stock_column = "d.stock" if any(r[1]=="stock" for r in db.execute("PRAGMA epc.table_info(details)")) else "NULL"
            db.execute("INSERT INTO nomenclature_types VALUES ('RENAULT') ON CONFLICT(code) DO NOTHING")
            db.execute(f"""
                WITH model_info AS (
                    SELECT f.part_number, COUNT(*) AS n, MAX(m.year) AS newest
                    FROM fitment f JOIN models m ON f.model_id=m.id GROUP BY f.part_number
                )
                INSERT INTO articles (
                    part_number, nomenclature_type, english_name, price_krw, sale_price_usd,
                    net_weight_kg, cube_volume_cm3, length_cm, width_cm, height_cm, model_count, newest_year, stock_qty
                )
                SELECT d.part_no, 'RENAULT', d.part_name, d.price_krw, d.sale_price_usd, d.max_weight_kg,
                       d.volume_ccm, cube_side(d.volume_ccm), cube_side(d.volume_ccm), cube_side(d.volume_ccm),
                       i.n, i.newest, {stock_column} FROM epc.details d JOIN model_info i ON i.part_number=d.part_no
                WHERE true
                ON CONFLICT(part_number, nomenclature_type) DO UPDATE SET
                    english_name=excluded.english_name, price_krw=excluded.price_krw,
                    sale_price_usd=excluded.sale_price_usd, net_weight_kg=excluded.net_weight_kg,
                    cube_volume_cm3=excluded.cube_volume_cm3, length_cm=excluded.length_cm,
                    width_cm=excluded.width_cm, height_cm=excluded.height_cm,
                    model_count=excluded.model_count, newest_year=excluded.newest_year,
                    stock_qty=COALESCE(excluded.stock_qty,articles.stock_qty)
            """)
            db.execute("""
                DELETE FROM article_models WHERE nomenclature_type='RENAULT'
                AND part_number IN (SELECT part_number FROM fitment)
                AND NOT EXISTS (SELECT 1 FROM fitment f WHERE f.part_number=article_models.part_number
                                AND f.model_id=article_models.model_id)
            """)
            db.execute("""
                INSERT INTO article_models(part_number, model_id, nomenclature_type)
                SELECT part_number, model_id, 'RENAULT' FROM fitment WHERE true
                ON CONFLICT(part_number, nomenclature_type, model_id) DO NOTHING
            """)
            # Reimporting a marked Renault part must keep the sale price consistent
            # with the saved catalog formula when the supplier purchase price changes.
            columns = {r[1] for r in db.execute("PRAGMA table_info(articles)")}
            marked_filter = """nomenclature_type='RENAULT' AND extra_markup_krw<>0
                AND part_number IN (SELECT part_no FROM epc.details)"""
            if (
                "extra_markup_krw" in columns
                and db.execute(
                    "SELECT 1 FROM articles WHERE " + marked_filter + " LIMIT 1"
                ).fetchone()
            ):
                sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
                from app.services.parts_pricing import SaleFormula, amount_usd

                saved = db.execute(
                    "SELECT formula FROM catalog_pricing WHERE id=1"
                ).fetchone()
                if saved is None:
                    raise ValueError(
                        "Missing pricing formula for marked Renault articles"
                    )
                formula = SaleFormula.parse(saved[0])
                db.create_function(
                    "marked_price",
                    2,
                    lambda won, markup: amount_usd(formula, won, markup),
                )
                db.execute(
                    "UPDATE articles SET sale_price_usd=marked_price(price_krw,extra_markup_krw) WHERE "
                    + marked_filter
                )
            links = db.execute("SELECT COUNT(*) FROM fitment").fetchone()[0]
            return expected, links


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path)
    parser.add_argument("epc", type=Path)
    args = parser.parse_args()
    print("Imported articles and model links:", import_renault(args.catalog, args.epc))
