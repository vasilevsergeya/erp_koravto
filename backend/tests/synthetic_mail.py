"""Unique, non-routable identities for isolated MIME and database tests."""

from email.headerregistry import Address
from uuid import uuid4


def mailbox_id():
    return Address(username=uuid4().hex, domain="test.invalid").addr_spec


def message_ref():
    return f"<{mailbox_id()}>"
