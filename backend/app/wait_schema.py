import time

from sqlalchemy import text

from app.core.db import engine

EXPECTED_REVISION = "0027_thanks_paragraphs"


def wait_schema():
    for attempt in range(120):
        try:
            with engine.connect() as connection:
                if (
                    connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
                    == EXPECTED_REVISION
                ):
                    break
        except Exception:
            pass
        time.sleep(1)
    else:
        raise SystemExit("Database migrations did not become ready")


if __name__ == "__main__":
    wait_schema()
