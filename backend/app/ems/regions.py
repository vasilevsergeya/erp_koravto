"""Read the local postal index. No customer data leaves the ERP."""

import logging
import re
import sqlite3
from contextlib import closing
from pathlib import Path

INDEX = Path("/data/nomenclature/ems-regions.sqlite3")
log = logging.getLogger(__name__)


def postal_key(value: str) -> str:
    # Preserve leading zeros. Never guess a prefix or match a nearby postcode.
    if not re.fullmatch(r"[a-zA-Z0-9 -]{1,20}", value):
        return ""
    return value.upper().replace(" ", "").replace("-", "")


def lookup(country: str, postal: str) -> str:
    key = postal_key(postal)
    if not re.fullmatch("[A-Z]{2}", country) or not key:
        return ""
    try:
        # The importer publishes new files by atomic replacement only.
        uri = INDEX.as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as db:
            row = db.execute(
                "SELECT r.value FROM postcodes p JOIN regions r ON r.id=p.region_id "
                "WHERE p.country=? AND p.postal=? AND p.region_id > 0",
                (country, key),
            ).fetchone()
            return row[0] if row else ""
    except (OSError, sqlite3.Error):
        log.warning("EMS postal index unavailable", exc_info=True)
        return ""
