"""Import exact Renault quantities into the catalog from the completed EPC details run."""

import argparse
from pathlib import Path
import sqlite3


def run(catalog, source):
    with sqlite3.connect(catalog.as_uri() + "?mode=rw", uri=True, timeout=30) as db:
        db.execute("ATTACH DATABASE ? AS epc", (source.as_uri() + "?mode=ro",))
        db.execute("BEGIN")
        if db.execute("""SELECT count(*) FROM epc.details WHERE stock IS NOT NULL AND
                (typeof(stock)!='integer' OR stock<0)""").fetchone()[0]:
            raise ValueError("Invalid source quantities")
        if not any(
            r[1] == "stock_qty" for r in db.execute("PRAGMA table_info(articles)")
        ):
            db.execute(
                "ALTER TABLE articles ADD COLUMN stock_qty INTEGER CHECK(stock_qty>=0)"
            )
        db.execute("""UPDATE articles SET stock_qty=(SELECT stock FROM epc.details WHERE part_no=articles.part_number)
                      WHERE nomenclature_type='RENAULT'""")
        print(
            db.execute("""SELECT count(*),sum(stock_qty>0),sum(stock_qty=0),sum(stock_qty IS NULL)
                          FROM articles WHERE nomenclature_type='RENAULT'""").fetchone()
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("catalog", type=Path)
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    run(args.catalog.resolve(), args.source.resolve())
