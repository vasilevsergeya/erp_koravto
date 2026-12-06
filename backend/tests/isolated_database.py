import os
import secrets
import subprocess
from contextlib import contextmanager
from unittest.mock import patch

import psycopg
from psycopg import sql
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url

from app.core.config import config
from app.core.db import SessionLocal, engine
from app.core.settings import invalidate_settings


@contextmanager
def isolated_database():
    """Point the API sessions and their child processes at the same disposable database."""
    base = make_url(config().database_url)
    name = "crm_suite_test_" + secrets.token_hex(8)
    dsn = base.set(drivername="postgresql").render_as_string(hide_password=False)
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            url = base.set(database=name)
            isolated = create_engine(url, hide_parameters=True)
            with patch.dict(os.environ, DATABASE_URL=url.render_as_string(hide_password=False)):
                subprocess.run(["python", "-m", "app.migrate"], check=True)
                invalidate_settings()
                SessionLocal.configure(bind=isolated)
                try:
                    with patch("app.main.engine", isolated):
                        yield
                finally:
                    SessionLocal.configure(bind=engine)
                    isolated.dispose()
                    invalidate_settings()
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
