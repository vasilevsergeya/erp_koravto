"""Run on the source host. Produce a private runtime bundle, never print its contents."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

source = Path.cwd()
sys.path.insert(0, str(source))
from accounts import database
from ddp_settings import active_group
from payments import account_for_partner
from shipping import get_settings
from shipping_destinations import checkout_country_codes

MODULES = """accounts admin_api ddp_checkout ddp_settings exchange_rates openai_credentials
openai_translator packing packing_service packing_settings partner_domains payments product_fields
product_store search_prompt settings shipping shipping_destinations shipping_pricing shipping_weights
storefront_languages""".split()
os.umask(0o077)
with database() as db:
    partner = dict(
        db.execute(
            "SELECT id,currency,exchange_rate FROM partners WHERE slug='global' AND active=1 AND shipping_enabled=1"
        ).fetchone()
    )
    shipping = get_settings(db, partner["id"])
    config = {
        k: v
        for k, v in shipping.items()
        if k.startswith("packing_")
        or k
        in {
            "client_id",
            "client_secret",
            "account_number",
            "environment",
            "origin_json",
            "pickup_type",
            "markup_percent",
            "revision",
            "partner_id",
        }
    }
    account = account_for_partner(db, partner["id"])
    paypal = {k: account[k] for k in ("client_id", "client_secret", "environment")}
    duties = {
        code: g
        for code in checkout_country_codes()
        if (g := active_group(db, partner["id"], code))
    }
    assert partner["currency"] == "USD" and config["packing_v2_enabled"]
    assert all(
        config[k] for k in ("client_id", "client_secret", "account_number")
    ) and all(paypal.values())
with tempfile.TemporaryDirectory() as work:
    private = Path(work) / "provider.json"
    private.write_text(
        json.dumps(dict(partner=partner, shipping=config, paypal=paypal, duties=duties))
    )
    with tarfile.open(sys.argv[1], "x:gz") as archive:
        archive.add(private, arcname="provider.json")
        for module in MODULES:
            archive.add(source / (module + ".py"), arcname="runtime/" + module + ".py")
        revision = Path(work) / "REVISION"
        revision.write_bytes(subprocess.check_output(["git", "rev-parse", "HEAD"]))
        archive.add(revision, arcname="runtime/REVISION")
