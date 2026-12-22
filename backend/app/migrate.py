from alembic import command
from alembic.config import Config
from sqlalchemy import text

from app.core.db import engine
from app.ems import registration_mode
from app.ems.schema import enable_production
from app.fedex.model import FedexDocument
from app.services.delivery import ShipmentStatus


def main():
    config = Config("alembic.ini")
    with engine.connect() as connection:
        # Serialize migrations even if multiple API containers start together.
        connection.execute(text("SET statement_timeout = '120s'"))
        connection.execute(text("SELECT pg_advisory_lock(1182347001)"))
        connection.commit()
        try:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            # Additive, API-only table. Workers keep their existing Alembic revision.
            FedexDocument.__table__.create(connection, checkfirst=True)
            ShipmentStatus.__table__.create(connection, checkfirst=True)
            if registration_mode() == "production":
                enable_production(connection)
            connection.commit()
        finally:
            connection.rollback()
            connection.execute(text("SELECT pg_advisory_unlock(1182347001)"))
            connection.commit()


if __name__ == "__main__":
    main()
