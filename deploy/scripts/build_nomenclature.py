"""Build the read-only ERP catalog from a Mobis catalog and the type 3 estimates.

Usage: python build_nomenclature.py catalog.sqlite mobis_type3.sqlite output.sqlite
The destination directory must exist. A successful build atomically replaces the file.
"""

import argparse
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

if __package__:
    from .onec_catalog_models import preserve_article_matches, preserve_onec_models
else:
    from onec_catalog_models import preserve_article_matches, preserve_onec_models


def preserve_other_makes(db, output):
    """Keep other makes and their typed fitments when rebuilding the Mobis portion."""
    db.execute("ATTACH ? AS previous", (output.resolve().as_uri() + "?mode=ro",))
    if not db.execute("PRAGMA previous.table_info(models)").fetchall():
        return
    preserve_onec_models(db)
    db.execute("""
        INSERT INTO models(brand,model_code,name_en,name_ko,year)
        SELECT brand,model_code,name_en,name_ko,year FROM previous.models p
        WHERE NOT EXISTS (SELECT 1 FROM models m WHERE m.brand=p.brand AND m.model_code=p.model_code)
          AND p.brand NOT IN (SELECT DISTINCT brand FROM raw.catalog)
    """)
    if not db.execute("PRAGMA previous.table_info(nomenclature_types)").fetchall():
        return
    db.execute("""
        INSERT INTO nomenclature_types(code) SELECT code FROM previous.nomenclature_types
        WHERE code<>'MOBS'
    """)
    if not db.execute("SELECT 1 FROM nomenclature_types WHERE code<>'MOBS' LIMIT 1").fetchone():
        return
    db.execute("""
        INSERT INTO articles (
            part_number, english_name, korean_name, price_krw, sale_price_usd, hs_code, net_weight_kg,
            length_cm, width_cm, height_cm, model_count, newest_year, nomenclature_type, cube_volume_cm3
        )
        SELECT part_number, english_name, korean_name, price_krw, sale_price_usd, hs_code, net_weight_kg,
               length_cm, width_cm, height_cm, model_count, newest_year, nomenclature_type, cube_volume_cm3
        FROM previous.articles WHERE nomenclature_type<>'MOBS'
    """)
    db.execute("""
        INSERT INTO article_models(part_number,nomenclature_type,model_id)
        SELECT am.part_number,am.nomenclature_type,
               (SELECT m.id FROM models m WHERE m.brand=p.brand AND m.model_code=p.model_code)
        FROM previous.article_models am JOIN previous.models p ON p.id=am.model_id
        WHERE am.nomenclature_type<>'MOBS'
    """)
    preserve_article_matches(db)
    if db.execute("PRAGMA previous.table_info(article_compatible_numbers)").fetchone():
        db.execute("""CREATE TABLE article_compatible_numbers (
            part_number TEXT NOT NULL COLLATE NOCASE, nomenclature_type TEXT NOT NULL,
            compatible_number TEXT NOT NULL COLLATE NOCASE,
            PRIMARY KEY(part_number,nomenclature_type,compatible_number),
            FOREIGN KEY(part_number,nomenclature_type) REFERENCES articles ON DELETE CASCADE
        ) WITHOUT ROWID""")
        db.execute("""INSERT INTO article_compatible_numbers
            SELECT r.part_number,r.nomenclature_type,r.compatible_number
            FROM previous.article_compatible_numbers r JOIN articles a
            USING(part_number,nomenclature_type)""")


def restore_markups(db, pricing_formula):
    """Apply the saved markups to the new purchase prices after all makes are present."""
    if not db.execute("PRAGMA previous.table_info(catalog_pricing)").fetchall():
        return
    saved = db.execute("SELECT formula FROM previous.catalog_pricing WHERE id=1").fetchone()
    if saved is None:
        return

    # The catalog builder also runs outside the backend container.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
    from app.services.parts_pricing import SaleFormula, amount_usd

    expression = pricing_formula if pricing_formula is not None else saved[0]
    formula = SaleFormula.parse(expression)
    db.execute("INSERT INTO catalog_pricing(id, formula) VALUES (1, ?)", (expression,))
    rows = db.execute("""
        SELECT a.part_number, a.nomenclature_type, a.price_krw, p.extra_markup_krw
        FROM previous.articles p JOIN articles a USING(part_number, nomenclature_type)
        WHERE p.extra_markup_krw <> 0
    """).fetchall()
    for number, item_type, purchase, markup in rows:
        price = amount_usd(formula, purchase, markup)
        db.execute("""
            UPDATE articles SET extra_markup_krw=?, sale_price_usd=?
            WHERE part_number=? AND nomenclature_type=?
        """, (markup, price, number, item_type))


def build(catalog: Path, estimates: Path, output: Path, pricing_formula: str | None = None):
    if output.resolve() in {catalog.resolve(), estimates.resolve()}:
        raise ValueError("Output must be separate from both source files")
    fd, temporary = tempfile.mkstemp(dir=output.parent, suffix=".sqlite.tmp")
    os.close(fd)
    try:
        with closing(sqlite3.connect(temporary, uri=True)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            for alias, source in [("raw", catalog), ("estimates", estimates)]:
                db.execute(f"ATTACH DATABASE ? AS {alias}", (source.resolve().as_uri() + "?mode=ro",))
            db.executescript("""
                CREATE TABLE articles (
                    part_number TEXT PRIMARY KEY COLLATE NOCASE,
                    english_name TEXT, korean_name TEXT, price_krw INTEGER, sale_price_usd REAL,
                    hs_code TEXT, net_weight_kg REAL, length_cm REAL, width_cm REAL, height_cm REAL,
                    model_count INTEGER NOT NULL DEFAULT 0, newest_year INTEGER
                ) WITHOUT ROWID;
                CREATE TABLE models (
                    id INTEGER PRIMARY KEY, brand TEXT NOT NULL, model_code TEXT NOT NULL,
                    name_en TEXT, name_ko TEXT, year INTEGER, UNIQUE(brand, model_code)
                );
                CREATE TABLE article_models (
                    part_number TEXT COLLATE NOCASE REFERENCES articles(part_number),
                    model_id INTEGER REFERENCES models(id),
                    PRIMARY KEY(part_number, model_id)
                ) WITHOUT ROWID;
            """)
            db.executescript(Path(__file__).with_name("nomenclature_types.sql").read_text())
            db.executescript(Path(__file__).with_name("nomenclature_keys.sql").read_text())
            db.executescript("""
                ALTER TABLE articles ADD COLUMN extra_markup_krw INTEGER NOT NULL DEFAULT 0;
                CREATE TABLE catalog_pricing (id INTEGER PRIMARY KEY CHECK(id=1), formula TEXT NOT NULL);
                BEGIN;
                INSERT INTO models(brand,model_code,name_en,name_ko,year)
                SELECT brand,model_code,MAX(NULLIF(TRIM(car_model_EN),'')),
                       MAX(NULLIF(TRIM(car_model),'')),MAX(year)
                FROM raw.catalog WHERE NULLIF(TRIM(model_code),'') IS NOT NULL GROUP BY brand,model_code;

                WITH parts AS (
                    SELECT part_number,
                           MIN(NULLIF(TRIM(english_name),'')) AS en,
                           MIN(NULLIF(TRIM(korean_name),'')) AS ko,
                           MAX(price_krw) AS krw, MAX(sale_price_usd) AS usd,
                           MAX(NULLIF(TRIM(hs_code),'')) AS hs, MAX(net_weight_kg) AS weight,
                           MAX(length_cm) AS length, MAX(width_cm) AS width, MAX(height_cm) AS height
                    FROM raw.catalog WHERE NULLIF(TRIM(part_number),'') IS NOT NULL
                    GROUP BY part_number COLLATE NOCASE
                )
                INSERT INTO articles(part_number,english_name,korean_name,price_krw,sale_price_usd,
                                     hs_code,net_weight_kg,length_cm,width_cm,height_cm)
                SELECT p.part_number,p.en,p.ko,p.krw,p.usd,COALESCE(e.hs_code,p.hs),
                       COALESCE(e.net_weight_kg,p.weight),COALESCE(e.length_cm,p.length),
                       COALESCE(e.width_cm,p.width),COALESCE(e.height_cm,p.height)
                FROM parts p LEFT JOIN estimates.mobis_type3_parts e ON e.part_number=p.part_number;

                INSERT INTO article_models(part_number,model_id)
                SELECT DISTINCT c.part_number COLLATE NOCASE, m.id
                FROM raw.catalog c JOIN models m USING(brand,model_code)
                WHERE NULLIF(TRIM(c.part_number),'') IS NOT NULL;
                UPDATE articles SET (model_count,newest_year) = (
                    SELECT COUNT(*),MAX(m.year) FROM article_models am JOIN models m ON m.id=am.model_id
                    WHERE am.part_number=articles.part_number AND am.nomenclature_type=articles.nomenclature_type
                );
            """)
            parts, models, links, counted = db.execute("""
                SELECT (SELECT COUNT(*) FROM articles), (SELECT COUNT(*) FROM models),
                       (SELECT COUNT(*) FROM article_models), (SELECT SUM(model_count) FROM articles)
            """).fetchone()
            expected = db.execute("""
                SELECT COUNT(DISTINCT part_number COLLATE NOCASE) FROM raw.catalog
                WHERE NULLIF(TRIM(part_number),'') IS NOT NULL
            """).fetchone()[0]
            if parts != expected or links != counted or db.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Catalog validation failed")
            if output.exists():
                preserve_other_makes(db, output)
                restore_markups(db, pricing_formula)
                parts, models, links = db.execute("""
                    SELECT (SELECT COUNT(*) FROM articles), (SELECT COUNT(*) FROM models),
                           (SELECT COUNT(*) FROM article_models)
                """).fetchone()
            db.commit()
            if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise ValueError("Catalog integrity check failed")
        os.chmod(temporary, 0o644)
        os.replace(temporary, output)
        print(f"{parts} articles, {models} models, {links} article-model links")
    finally:
        Path(temporary).unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("catalog", "estimates", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--pricing-formula", help="Current ERP formula for previously marked-up articles")
    args = parser.parse_args()
    build(args.catalog, args.estimates, args.output, args.pricing_formula)
