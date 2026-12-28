from alembic import command
from alembic.config import Config
from sqlalchemy import Table, text

from app.core.db import engine
from app.ems import registration_mode
from app.ems.schema import enable_production
from app.fedex.model import FedexDocument
from app.services.delivery import ShipmentStatus
from app.services.delivery_history import ShipmentStatusChange, seed_history
from app.services.onec_dialog_links import ConversationOneCLink
from app.services.paypal_journal import PayPalDay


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
            # Additive, API-only tables. Workers keep their existing Alembic revision.
            for table in (
                FedexDocument.__table__, ShipmentStatus.__table__,
                ShipmentStatusChange.__table__, PayPalDay.__table__,
                ConversationOneCLink.__table__,
            ):
                assert isinstance(table, Table)
                table.create(connection, checkfirst=True)
            seed_history(connection)
            if registration_mode() == "production":
                enable_production(connection)
            connection.commit()
        finally:
            connection.rollback()
            connection.execute(text("SELECT pg_advisory_unlock(1182347001)"))
            connection.commit()


if __name__ == "__main__":
    main()
