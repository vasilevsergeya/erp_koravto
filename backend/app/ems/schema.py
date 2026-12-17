"""Opt-in EMS extension, independent of the schema revision used by workers."""

from sqlalchemy import text


def enable_production(connection):
    # Called inside the API migration transaction under its advisory lock. The
    # workers don't access EMS. No rebuild or revision change is required for them.
    installed = connection.scalar(text("""
        SELECT EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = 'ems_documents'::regclass
            AND conname = 'ems_documents_production_mode_check'
        )
    """))
    if not installed:
        connection.execute(text("SET LOCAL lock_timeout = '5s'"))
        connection.execute(text("""
            ALTER TABLE ems_documents
            DROP CONSTRAINT ems_documents_mode_check,
            ADD CONSTRAINT ems_documents_production_mode_check
                CHECK (mode IN ('preview','dev','production'))
        """))
    # One initial request per invoice, then one confirmed successor per predecessor.
    # A refused request can be corrected. Uncertain requests never release the lock.
    connection.execute(text("SET LOCAL lock_timeout = '5s'"))
    connection.execute(text("""
        CREATE UNIQUE INDEX IF NOT EXISTS uq_ems_invoice_successor
        ON ems_documents (invoice_id, (COALESCE(receipt->>'previous_id', '')))
        WHERE mode = 'production' AND state <> 'rejected'
    """))
    connection.execute(text("DROP INDEX IF EXISTS uq_ems_live_invoice"))
