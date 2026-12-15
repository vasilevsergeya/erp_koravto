"""Korea Post registration is enabled explicitly on the API server."""

import os


def registration_mode() -> str:
    return "production" if os.environ.get("EMS_PRODUCTION") == "1" else "dev"
