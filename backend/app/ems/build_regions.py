"""Build the read-only EMS index offline from the four GeoNames ZIP files."""

import argparse
import hashlib
import os
import re
import sqlite3
import tempfile
import unicodedata
import zipfile
from contextlib import closing
from functools import lru_cache
from pathlib import Path

from .regions import postal_key

ARCHIVES = {
    "allCountries.zip": "allCountries.txt",
    "GB_full.csv.zip": "GB_full.txt",
    "CA_full.csv.zip": "CA_full.txt",
    "NL_full.csv.zip": "NL_full.txt",
}
# Compare source regions before transliterating. Different names can fold to the same ASCII.
TRANSLATE = str.maketrans({
    "ə": "a", "Ə": "A", "ø": "o", "Ø": "O", "ł": "l", "Ł": "L", "đ": "d", "Đ": "D", "ß": "ss",
    "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE", "ı": "i", "ð": "d", "Ð": "D",
    "’": "", "'": "", "&": " and ", "–": "-", "‘": "",
})
RU = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
              "a b v g d e yo zh z i y k l m n o p r s t u f kh ts ch sh shch - y - e yu ya".split(),
              strict=True))
CYRILLIC = str.maketrans({k: v.replace("-", "") for a, b in RU.items()
                         for k, v in [(a, b), (a.upper(), b.capitalize())]})


def printable(country: str, name: str) -> str:
    if country == "DE" and name == "Land Berlin":
        return "Berlin"
    if country == "BG" and " / " in name:
        name = name.split(" / ", 1)[1]
    if country == "RU":
        name = name.translate(CYRILLIC)
    raw = unicodedata.normalize("NFKD", name.translate(TRANSLATE))
    value = " ".join("".join(c for c in raw if not unicodedata.combining(c)).split())
    if not re.fullmatch(r"[a-zA-Z0-9 .,/()\-]{1,50}", value) or not re.search("[a-zA-Z]", value):
        return ""
    return value


@lru_cache(maxsize=16384)
def region(country: str, state: str, code: str, county: str) -> tuple[str, str]:
    # The UK example is a county. Northern Ireland often has only admin1.
    name = county if country == "GB" and county else state
    if not name:
        return "", ""
    identity = state + "/" + name if country == "GB" else name
    if country in {"US", "CA", "AU"} and re.fullmatch(r"[A-Z]{2,3}", code):
        return identity, code
    return identity, printable(country, name)


def create_tables(db):
    db.executescript("""
        CREATE TABLE sources(archive TEXT PRIMARY KEY, sha256 TEXT, rows INTEGER);
        CREATE TABLE regions(id INTEGER PRIMARY KEY, country TEXT, source TEXT, value TEXT);
        CREATE TABLE postcodes(
            country TEXT, postal TEXT, region_id INTEGER NOT NULL,
            PRIMARY KEY(country, postal)
        ) WITHOUT ROWID;
    """)


def admin_names(path):
    names = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        key, _, ascii_name, _ = line.split("\t")
        if key in names and names[key] != ascii_name:
            names[key] = ""
        else:
            names[key] = ascii_name
    return names


def ingest(db, rows, scope="", names=None):
    # 0 = cannot resolve, -1 = multiple candidates. Neither can become valid later.
    catalog = {(cc, src, val): i for i, cc, src, val in db.execute("SELECT * FROM regions")}
    count = 0

    def records():
        nonlocal count
        for line in rows:
            cols = line.decode("utf-8").rstrip("\r\n").split("\t")
            if len(cols) != 12 or not re.fullmatch("[A-Z]{2}", cols[0]):
                raise ValueError("Unexpected GeoNames record")
            cc = cols[0]
            if scope and cc != scope:
                raise ValueError("Wrong country in full postcode file")
            count += 1
            if not scope and cc in {"GB", "NL", "CA"}:
                continue  # These rows are prefixes. Use the complete exports instead.
            key = postal_key(cols[1])
            if not key:
                continue
            state, code = cols[3].strip(), cols[4].strip()
            src, value = region(cc, state, code, cols[5].strip() if cc == "GB" else "")
            # GeoNames supplies only admin1 codes for UAE and only Korean names for KR.
            if not value and names and code and cc in {"AE", "KR"}:
                fallback = names.get(f"{cc}.{code}", "")
                if fallback:
                    src = code + "/" + state
                    value = printable(cc, fallback)
            index = 0
            if value:
                entry = (cc, src, value)
                if entry not in catalog:
                    catalog[entry] = len(catalog) + 1
                    db.execute("INSERT INTO regions VALUES(?,?,?,?)", (catalog[entry], *entry))
                index = catalog[entry]
            yield cc, key, index

    db.executemany("""
        INSERT INTO postcodes VALUES (?,?,?)
        ON CONFLICT(country, postal) DO UPDATE SET region_id =
            CASE WHEN region_id=0 OR excluded.region_id=0 THEN 0 ELSE -1 END
        WHERE region_id<>excluded.region_id
    """, records())
    return count


def build(sources: Path, destination: Path):
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as temp:
        path = Path(temp.name)
    try:
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA cache_size=-65536")
            create_tables(db)
            names = admin_names(sources / "admin1CodesASCII.txt")
            for filename, member in ARCHIVES.items():
                source = sources / filename
                with source.open("rb") as raw:
                    checksum = hashlib.file_digest(raw, "sha256").hexdigest()
                    with zipfile.ZipFile(raw) as z, z.open(member) as f:
                        count = ingest(db, f, "" if filename == "allCountries.zip" else filename[:2], names)
                if count < 100000:
                    raise ValueError(f"Unexpectedly small archive: {filename}")
                db.execute("INSERT INTO sources VALUES (?,?,?)", (filename, checksum, count))
                db.commit()
                print(filename, count, flush=True)
            stats = db.execute("""
                SELECT count(DISTINCT country), count(*), sum(region_id>0),
                       sum(region_id<0), sum(region_id=0) FROM postcodes
            """).fetchone()
            print("countries, keys, resolved, ambiguous, missing:", stats, flush=True)
            if stats[0] < 100 or stats[2] < 3000000 or db.execute(
                "PRAGMA quick_check"
            ).fetchone() != ("ok",):
                raise ValueError("GeoNames index failed verification")
        path.chmod(0o644)
        os.replace(path, destination)
    finally:
        path.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    build(args.sources, args.destination)
